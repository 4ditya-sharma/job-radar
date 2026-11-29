#!/usr/bin/env python3
"""Job radar for the Levelling System app.

Once a week (or when you press "Run workflow" on GitHub) this script:
  1. collects internships, apprenticeships, fellowships, research roles and
     entry-level jobs from free, public job feeds,
  2. keeps the ones in India or remote that a 2028-batch B.Tech student can apply to,
  3. labels each one: good chance / stretch / needs experience, with the reasons,
  4. checks the official pages of the programs in your Applications tab and flags changes,
  5. writes everything to data/jobs.json, which the workflow publishes to the radar-data branch
     (main holds only code); the app's "Check for new jobs" button and index.html read it from there.

Standard library only: no pip installs needed. Settings live in radar_config.json.
Run locally with:  python radar.py
"""
import datetime as dt
import gzip
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "radar_config.json")
WATCH_PATH = os.path.join(ROOT, "watch_pages.json")
OUT_PATH = os.path.join(ROOT, "data", "jobs.json")
SEEN_PATH = os.path.join(ROOT, "state", "seen.json")
PAGES_STATE_PATH = os.path.join(ROOT, "state", "pages.json")
STATE_PATH = os.path.join(ROOT, "state", "radar_state.json")
CARRY_PATH = os.path.join(ROOT, "state", "carry.json")
REGISTRY_CACHE_PATH = os.path.join(ROOT, ".cache", "registry_cache.json")  # kept between GitHub runs by actions/cache, refreshed weekly
PAGES_DIR = os.path.join(ROOT, "state", "pages")
UA = "job-radar/1.1 (daily check of public job-board APIs; +https://github.com/%s)" % (os.environ.get("GITHUB_REPOSITORY") or "4ditya-sharma/job-radar")


# ---------------------------------------------------------------- time
def now_utc():
    fixed = os.environ.get("RADAR_NOW")
    if fixed:
        return dt.datetime.fromisoformat(fixed.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    return dt.datetime.now(dt.timezone.utc)


def iso(d):
    return d.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_time(v):
    """Accepts ISO strings, epoch seconds or epoch milliseconds. Returns aware datetime or None."""
    if v is None or v == "":
        return None
    try:
        if isinstance(v, (int, float)):
            x = float(v)
            if x > 1e11:  # milliseconds
                x /= 1000.0
            return dt.datetime.fromtimestamp(x, dt.timezone.utc)
        s = str(v).strip().replace("Z", "+00:00")
        s = re.sub(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}(:\d{2})?)\s*(UTC)?$", lambda m: m.group(1) + "T" + m.group(2) + "+00:00", s)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            s += "T00:00:00+00:00"
        d = dt.datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(dt.timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


# ---------------------------------------------------------------- http
def http_get(url, headers=None, timeout=40):
    """GET a URL. Returns (status, content_type, bytes). Raises on network failure."""
    h = {"User-Agent": UA, "Accept-Encoding": "gzip", "Accept": "application/json, text/html;q=0.9, */*;q=0.5"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            if r.headers.get("Content-Encoding", "") == "gzip":
                body = gzip.decompress(body)
            return r.status, r.headers.get("Content-Type", ""), body
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", "") if e.headers else "", b""


def get_json(url, tries=2):
    last = None
    for i in range(tries):
        try:
            status, _ctype, body = http_get(url)
            if status == 404:
                raise NotFound(url)
            if status >= 400:
                raise RuntimeError(f"HTTP {status}")
            return json.loads(body.decode("utf-8", "replace"))
        except NotFound:
            raise
        except Exception as e:  # network hiccup or bad JSON: retry once
            last = e
            time.sleep(2 + 3 * i)
    raise RuntimeError(str(last))


class NotFound(Exception):
    pass


def http_post(url, body, timeout=30):
    """POST a JSON body. Returns (status, content_type, bytes)."""
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json", "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
            if r.headers.get("Content-Encoding", "") == "gzip":
                data = gzip.decompress(data)
            return r.status, r.headers.get("Content-Type", ""), data
    except urllib.error.HTTPError as e:
        return e.code, "", b""


def post_json(url, body):
    status, _ct, data = http_post(url, body)
    if status == 404:
        raise NotFound(url)
    if status >= 400:
        raise RuntimeError(f"HTTP {status}")
    return json.loads(data.decode("utf-8", "replace"))


def gh_api(url, payload, token, method="POST"):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers={
        "User-Agent": UA, "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


# ---------------------------------------------------------------- text helpers
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"[ \t\r\f\v]+")


def strip_html(s):
    if not s:
        return ""
    s = html.unescape(str(s))
    s = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr|section|article)>", "\n", s)
    s = TAG_RE.sub(" ", s)
    s = html.unescape(s)
    s = WS_RE.sub(" ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def clip(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


# ---------------------------------------------------------------- classification rules
def rx(p):
    return re.compile(p, re.I)


INDIA_RE = rx(r"\b(india|indian|bengaluru|bangalore|hyderabad|pune|mumbai|bombay|delhi|new delhi|gurugram|gurgaon|noida|"
              r"greater noida|chennai|kolkata|ahmedabad|jaipur|kochi|cochin|thiruvananthapuram|trivandrum|coimbatore|indore|"
              r"chandigarh|mohali|lucknow|nagpur|vadodara|bhubaneswar|mysuru|mysore|visakhapatnam|vizag|surat|goa|kanpur|"
              r"ghaziabad|faridabad|navi mumbai|thane|ncr|karnataka|maharashtra|telangana|tamil nadu|kerala|uttar pradesh|"
              r"haryana|gujarat|west bengal|rajasthan|madhya pradesh|odisha|andhra pradesh|bhopal|patna|dehradun|guwahati)\b")
REMOTE_RE = rx(r"\bremote\b|work from home|\bwfh\b|\banywhere\b|worldwide|fully distributed|home[- ]based")
REMOTE_OK_RE = rx(r"\b(india|apac|asia|asia[- ]pacific|worldwide|anywhere|global|globally|world|all countries|international|any location|any country)\b")
US_STATES = ("alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|illinois|indiana|iowa|"
             "kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|"
             "new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|"
             "south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|district of columbia")
COUNTRIES = ("us|usa|u\\.s\\.?|united states|america|americas|north america|canada|uk|united kingdom|england|scotland|ireland|europe|eu|emea|"
             "latam|latin america|brazil|mexico|argentina|chile|colombia|peru|australia|new zealand|philippines|africa|nigeria|kenya|"
             "egypt|south africa|israel|uae|dubai|saudi|qatar|turkey|spain|portugal|poland|netherlands|germany|france|italy|switzerland|"
             "sweden|norway|denmark|finland|austria|belgium|czechia|czech republic|romania|hungary|greece|ukraine|armenia|georgia|serbia|"
             "croatia|bulgaria|lithuania|latvia|estonia|china|hong kong|taiwan|japan|korea|singapore|malaysia|indonesia|thailand|vietnam|"
             "pakistan|bangladesh|sri lanka|nepal|est|pst|cet|gmt|cst|mst")
REMOTE_ABROAD_RE = rx(r"\b(" + COUNTRIES + "|" + US_STATES + r")\b")
US_CODE_RE = re.compile(r"(?:^|[\s,(/-])(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|"
                        r"OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)(?=$|[\s,)/-])")

KIND_RULES = [
    ("apprenticeship", rx(r"\bapprentice(ship)?s?\b")),
    ("research", rx(r"\bresearch (intern|internship|assistant|associate|fellow|trainee)\b|\bjunior research fellow\b|\bjrf\b|\bsrfp\b|summer research")),
    ("internship", rx(r"\bintern(ship)?s?\b|\bco-?op\b|summer (analyst|associate|student)|\bwinter (intern|school)\b|\bindustrial training\b|\bstudent (worker|researcher|developer)\b")),
    ("fellowship", rx(r"\bfellow(ship)?s?\b")),
    ("trainee", rx(r"\btrainee\b|graduate (engineer|program|programme|scheme|trainee)|new grads?\b|campus (hire|hiring|program)|early career|university grad|fresh graduate|freshers?\b")),
]
SENIOR_FELLOW_RE = rx(r"technical fellow|distinguished|senior fellow|principal fellow|post-?doc")
SENIOR_RE = rx(r"\b(senior|sr\.?|lead|principal|staff|manager|director|head|vp|vice president|architect|chief|cto|expert|"
               r"supervisor|mts\s*(2|3|ii|iii)|sme)\b|\b(sde|engineer|scientist|analyst|developer|consultant)[\s-]*(ii|iii|iv|2|3|4|5)\b|\bl[4-9]\b|\blevel\s*[3-9]\b")
JUNIOR_RE = rx(r"\bjunior\b|\bjr\.?\b|\bassociate (software|data|ml|machine|ai|engineer|developer|analyst)|\bentry[- ]level\b|"
               r"\bgraduate\b|\bfreshers?\b|\bassociate sde\b|\bsde[\s-]*(i|1)\b|\b(engineer|developer|scientist|analyst)[\s-]*(i|1)\b(?!\s*(i|1))|\bl[1-3]\b|\bnew grads?\b")
PHD_TITLE_RE = rx(r"\bph\.?\s?d\b|doctoral|post-?doc")

ML_RE = rx(r"machine learning|\bml\b|\bai\b|\ba\.i\.|artificial intelligence|deep learning|\bnlp\b|natural language|computer vision|"
           r"\bcv\b|\bllms?\b|gen\s?ai|generative|data scien|research|mlops|applied scien|reinforcement|neural|\bagentic\b|\bai agents?\b")
ML_STRICT_RE = rx(r"machine learning|\bml\b|\bai\b|artificial intelligence|deep learning|\bnlp\b|computer vision|\bllms?\b|gen\s?ai|"
                  r"data scien|mlops|applied scien|research scien|scientist|software|developer|\bsde\b|\bswe\b|full[\s-]?stack|backend|frontend")
TECH_ROLE_RE = rx(r"machine learning|\bml\b|deep learning|\bnlp\b|computer vision|\bllms?\b|data scien|mlops|scientist|research scien|research engineer|ai research|"
                  r"engineer|developer|software|\bsde\b|\bswe\b|programm|backend|full[\s-]?stack|data analy")
NON_CS_ENGG_RE = rx(r"\b(electrical|electronics?|hardware|mechanical|civil|chemical|manufacturing|technician|hvac|analog|rf|pcb|vlsi|asic|"
                    r"fpga|silicon|semiconductor|materials|aerospace|automotive|biomedical|biotech|process engineer|mechatronics|"
                    r"structural|petroleum|mining|metallurg\w*|instrumentation|power systems|substation|plant)\b")
DEGREE_TITLE_RE = rx(r"\bmba\b|\bmaster'?s?\b|\bmasters\b|\bm\.?\s?tech\b|\bms\b student|post-?graduate")
DATA_RE = rx(r"\bdata\b|analytics|analyst|business intelligence|\bbi\b|\bsql\b|statistic")
SWE_RE = rx(r"software|\bsde\b|\bswe\b|developer|backend|back-end|frontend|front-end|full[\s-]?stack|engineer|engineering|devops|\bsre\b|"
            r"cloud|platform|infrastructure|security|cyber|\bqa\b|\btest|automation|mobile|android|\bios\b|\bweb\b|embedded|firmware|"
            r"systems?\b|python|java\b|golang|c\+\+|programm|coding|\btech\b|technology|technical|\bit\b|computer|robotics|quant|algorithm\w*")
PRODUCT_RE = rx(r"\bproduct\b")
NONTECH_STRONG_RE = rx(r"\b(sales|marketing|growth marketing|seo|hr|human resources?|talent|recruit\w*|people (ops|operations|success|partner)|"
                       r"finance|financial analyst|accounting|accountant|account executive|legal|lawyer|content|copywrit\w*|social media|"
                       r"brand|graphic|video|animation|illustrat\w*|teach\w*|tutor|faculty|counsel\w*|telecaller|telesales|bpo|voice process|"
                       r"customer (success|support|service|care)|business development|\bbd\b|insurance|actuar\w*|audit\w*|tax|"
                       r"procurement|supply chain|logistics|merchandis\w*|fashion|hospitality|nurse|pharma\w*|medical (coder|writer)|"
                       r"data entry|back office|typist|computer operator|market research|equity research|ux research|user research|"
                       r"civil|mechanical|chemical|site engineer|production engineer|maintenance|autocad|hvac|real estate|"
                       r"strategy|consulting|consultant|operations|go-to-market|gtm|partnerships?|community)\b")
NONTECH_DESIGN_RE = rx(r"\b(ui/ux|ux|ui|product design|visual design|designer|design intern)\b")

EXP_PATTERNS = [
    rx(r"(\d{1,2})\s*(?:\+|plus)\s*(?:years?|yrs?)"),
    rx(r"(\d{1,2})\s*(?:-|–|—|to)\s*\d{1,2}\s*(?:years?|yrs?)"),
    rx(r"(?:minimum|min\.?|at least|atleast)\s*(?:of\s*)?(\d{1,2})\s*(?:years?|yrs?)"),
    rx(r"(\d{1,2})\s*(?:years?|yrs?)\s*(?:of\s*)?(?:relevant\s*|professional\s*|industry\s*|work\s*|hands[- ]on\s*|prior\s*)?(?:experience|exp\b)"),
]
EXP_CONTEXT_RE = rx(r"experience|\bexp\b|expertise|industry|professional|in a similar role|working")
EXP_NOT_RE = rx(r"\bold\b|of age|age limit|year (degree|program|course)|years? (degree|program|programme|course|b\.?tech)|"
                r"history|founded|in business|track record|we have|our team|team of|established|since 19|since 20")
FRESHER_RE = rx(r"\bfreshers?\b|no (prior |previous |work |professional )?experience (is )?(required|needed|necessary)|"
                r"0\s*(?:-|–|to)\s*[12]\s*(?:years?|yrs?)|\b0 years?\b|entry[- ]level|new grads?\b|recent grad\w*|"
                r"no experience|experience: ?fresher|freshers? (can|may|are welcome)")
STUDENT_RE = rx(r"currently (pursuing|enrolled|studying)|pre[- ]final|penultimate|final[- ]year|third[- ]year|3rd[- ]year|"
                r"undergrad\w*|students? (who are |currently )?(pursuing|enrolled|in)|pursuing (a |your )?(b\.?\s?tech|b\.?e\b|bachelor|degree)|"
                r"b\.?\s?tech students?|engineering students?|college students?|university students?")
DEGREE_HIGH_RE = rx(r"\bph\.?\s?d\b|doctoral|master'?s (students?|candidates?|degree (is )?required)|pursuing (a )?(master|m\.?\s?tech|ms\b|phd)|"
                    r"m\.?\s?tech students?|post-?graduate (students?|degree)")
DEGREE_UG_RE = rx(r"bachelor|b\.?\s?tech|\bb\.?e\.?\b|undergrad|b\.?sc|bca\b")
UNPAID_RE = rx(r"\bunpaid\b(?!\s+(leave|time|sabbatical|holidays?|days?|breaks?))|non[- ]?paid (internship|role|position)|internship is non[- ]?paid|without (a )?stipend|no stipend|stipend:? ?(nil|none|not provided)|registration fee|training fee|"
               r"security deposit|refundable deposit|pay (a |the )?fee|internship fee|program(me)? fee|course fee|certification fee|"
               r"fees? (of|is) (rs|inr|₹)")
STIPEND_RE = rx(r"stipend|₹|\binr\b|\brs\.?\s?\d|per month|/\s?month|\blpa\b|\bctc\b|salary|compensation|paid internship")
BATCH_RE = rx(r"(?:batch(?:es)?|graduat\w*|pass(?:ing)?[\s-]?outs?|passouts?|class of|graduation|graduating in|year of passing)\D{0,30}?((?:20\d\d)(?:\s*(?:/|,|&|and|or|-|–)\s*(?:20\d\d))*)")
BATCH_RE2 = rx(r"((?:20\d\d)(?:\s*(?:/|,|&|and|or|-|–)\s*(?:20\d\d))*)\s*(?:batch|graduates|grads|pass[\s-]?outs?|passouts?)")


# ---------------------------------------------------------------- your role profile (relevance)
# Which roles count as "yours". Edit "profile" in radar_config.json to change it; this is the default.
DEFAULT_PROFILE = {
    "min_weight": 2,
    "roles": [
        {"key": "ml", "label": "ML / AI", "weight": 3,
         "keywords": ["machine learning", "ml", "ai", "a.i.", "artificial intelligence", "deep learning", "nlp", "natural language",
                      "computer vision", "llm*", "genai", "gen ai", "generative", "data scien*", "mlops", "applied scien*",
                      "research scien*", "research engineer", "research intern", "ai research", "reinforcement learning", "neural",
                      "agentic", "ai agent*", "speech", "recommend*", "foundation model*", "model training"]},
        {"key": "data", "label": "Data", "weight": 2,
         "keywords": ["data analy*", "data engineer*", "analytics", "data intern", "data science", "business intelligence",
                      "quantitative", "quant", "statistic*", "analytics intern", "data platform"]},
        {"key": "swe", "label": "Software (your DSA track)", "weight": 2,
         "keywords": ["software", "sde", "swe", "developer", "backend", "back-end", "back end", "full stack", "full-stack", "fullstack",
                      "python", "c++", "golang", "java", "software engineer*", "platform engineer*", "backend engineer*", "infrastructure",
                      "distributed", "algorithm*", "programmer", "coding", "technology intern", "tech intern", "member of technical staff",
                      "mts", "full stack engineer*", "systems engineer*"]},
        {"key": "other", "label": "Other software", "weight": 1,
         "keywords": ["frontend", "front-end", "front end", "ui developer", "ui engineer", "web developer", "web", "mobile",
                      "android", "ios", "flutter", "react", "devops", "sre", "site reliability", "cloud", "security", "cyber",
                      "blockchain", "game", "unity", "embedded", "salesforce developer", "developer advocacy", "developer relations",
                      "devrel", "advocate"]},
    ],
    "avoid": ["qa", "quality assurance", "test engineer", "testing", "tester", "sdet", "technical support", "it support",
              "help desk", "helpdesk", "desktop support", "support engineer", "sap", "salesforce", "servicenow",
              "network engineer", "network admin*", "system admin*", "sysadmin", "business analyst", "product manag*",
              "program manag*", "project manag*", "scrum", "technical writer", "documentation", "solutions consultant",
              "presales", "pre-sales", "sales engineer", "implementation", "customer", "admin*", "sourcing", "specialist",
              "lab assistant", "production", "seal*", "drainage", "hydrology", "mechanical", "mechancial", "electrical",
              "civil", "structural", "manufacturing", "quality engineer", "process engineer", "field engineer", "service engineer"],
    "skills": [["Python", "python"], ["C++", "c++", "cpp"], ["SQL", "sql"], ["NumPy", "numpy"], ["pandas", "pandas"],
               ["scikit-learn", "scikit-learn", "sklearn", "scikit learn"], ["PyTorch", "pytorch", "torch"],
               ["TensorFlow", "tensorflow", "keras"], ["Hugging Face", "hugging face", "huggingface", "transformers"],
               ["LLMs", "llm*", "large language model*"], ["LangChain", "langchain", "llamaindex", "llama index"],
               ["RAG", "rag", "retrieval augmented"], ["NLP", "nlp", "natural language"], ["Computer vision", "computer vision", "opencv"],
               ["Statistics", "statistic*", "probability"], ["DSA", "data structures", "algorithms", "dsa", "competitive programming"],
               ["ML basics", "regression", "classification", "machine learning"], ["Deep learning", "deep learning", "neural network*", "cnn", "transformer"],
               ["Git", "git", "github"], ["Linux", "linux"], ["Jupyter", "jupyter", "colab"]],
}
_KW_CACHE = {}


def kw_regex(words):
    key = tuple(words)
    if key not in _KW_CACHE:
        parts = []
        for w in words:
            w = w.lower().strip()
            star = w.endswith("*")
            w = w.rstrip("*")
            parts.append(r"(?<![a-z0-9])" + re.escape(w) + ("" if star else r"(?![a-z0-9+#])"))
        _KW_CACHE[key] = re.compile("|".join(parts) or r"(?!x)x", re.I)
    return _KW_CACHE[key]


def relevance(title, dept, desc, profile):
    """Returns (role_key, role_label, weight, skills, source) or (None, ...) if it doesn't fit."""
    roles = profile.get("roles", [])
    t = title.lower()
    hits = [r for r in roles if kw_regex(r["keywords"]).search(t)]
    ml_keys = {r["key"] for r in roles if r.get("weight", 0) >= 3}
    source = "title"
    if not hits:
        # Title says little ("Intern", "Summer Intern 2027"): look at the team and the description instead
        body = f"{dept}\n{desc}".lower()
        scored = []
        for r in roles:
            n = len({m.group(0) for m in kw_regex(r["keywords"]).finditer(body)})
            if n >= 3:
                scored.append((r.get("weight", 1), r))
            elif n >= 2:
                scored.append((r.get("weight", 1) - 1, r))
        if not scored:
            return None, None, 0, [], "none"
        w, best = max(scored, key=lambda x: x[0])
        hits, source = [dict(best, weight=w)], "description"
    best = max(hits, key=lambda r: r.get("weight", 1))
    weight = best.get("weight", 1)
    if best["key"] not in ml_keys and any(r["key"] == "other" for r in hits):
        weight = min(weight, 1)  # e.g. "Frontend Developer": software, but not your track
    text = f"{title}\n{desc}"
    skills = [sk[0] for sk in profile.get("skills", []) if kw_regex(sk[1:]).search(text)]
    return best["key"], best.get("label", best["key"]), weight, skills, source


def detect_kind(title, hint=""):
    t = title or ""
    for kind, r in KIND_RULES:
        if r.search(t):
            if kind == "fellowship" and SENIOR_FELLOW_RE.search(t):
                return "job"
            return kind
    if re.search(r"\bGET\b", t):  # Graduate Engineer Trainee (case-sensitive on purpose)
        return "trainee"
    if re.search(r"\bintern", hint or "", re.I):
        return "internship"
    return "job"


def detect_field(title, dept):
    t = f"{title} {dept or ''}"
    if ML_RE.search(title):
        return "ml"
    if DATA_RE.search(title):
        return "data"
    if SWE_RE.search(title):
        return "swe"
    if PRODUCT_RE.search(title):
        return "product"
    # title says nothing; look at the team/department
    if ML_RE.search(dept or ""):
        return "ml"
    if DATA_RE.search(dept or ""):
        return "data"
    if SWE_RE.search(dept or ""):
        return "swe"
    return None


def classify_location(locs, remote_flag=False, country=None):
    """locs: list of location strings. Returns one of
    india, remote-india, remote-global, remote-unclear, remote-abroad, abroad, unknown."""
    text = " | ".join(x for x in locs if x)
    c = (country or "").strip().lower()
    is_india = bool(INDIA_RE.search(text)) or c in ("in", "ind", "india")
    is_remote = bool(remote_flag) or bool(REMOTE_RE.search(text))
    if is_india:
        return "remote-india" if is_remote else "india"
    if is_remote:
        if REMOTE_OK_RE.search(text):
            return "remote-global"
        if REMOTE_ABROAD_RE.search(text) or US_CODE_RE.search(text) or (c and c not in ("", "in")):
            return "remote-abroad"
        return "remote-unclear"
    return "abroad" if text.strip() else "unknown"


def min_experience(text, early):
    vals, used = [], []
    for p in EXP_PATTERNS:
        for m in p.finditer(text):
            a, b = m.start(), m.end()
            if any(a < y and b > x for x, y in used):  # "0-1 years": the range wins over the bare "1 years"
                continue
            used.append((a, b))
            window = text[max(0, a - 40): b + 55]
            if not EXP_CONTEXT_RE.search(window):
                continue
            if EXP_NOT_RE.search(text[max(0, a - 30): b + 25]):
                continue
            try:
                v = int(m.group(1))
            except (TypeError, ValueError):
                continue
            if v > 15:
                continue
            if early and v >= 5:  # in internship posts, big numbers are usually about the team or company
                continue
            vals.append(v)
    return max(vals) if vals else None


def batch_years(text):
    years = set()
    for r in (BATCH_RE, BATCH_RE2):
        for m in r.finditer(text):
            for y in re.findall(r"20\d\d", m.group(1)):
                y = int(y)
                if 2023 <= y <= 2032:
                    years.add(y)
    return sorted(years)


SAFE_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.I)


def evaluate(job, cfg, stats):
    """Decide whether to keep a job and label it. Returns the job (with label fields) or None."""
    title = (job.get("title") or "").strip()
    desc = (job.get("desc") or "")[:8000]
    dept = job.get("dept") or ""
    full = f"{title}\n{dept}\n{desc}"
    low_title = title.lower()

    def drop(reason):
        stats[reason] = stats.get(reason, 0) + 1
        return None

    if not title or not SAFE_URL_RE.match(str(job.get("url") or "")):
        return drop("incomplete")  # no title, or a link that isn't a plain web address
    if PHD_TITLE_RE.search(title) or DEGREE_TITLE_RE.search(title):
        return drop("phd_or_masters_only")
    kind = detect_kind(title, job.get("kind_hint", ""))
    early = kind in ("internship", "apprenticeship", "fellowship", "research", "trainee")
    if not early and SENIOR_RE.search(title):
        return drop("senior")

    field = detect_field(title, dept)
    strong_nontech = NONTECH_STRONG_RE.search(title) or (not field and NONTECH_STRONG_RE.search(dept))
    if strong_nontech and not TECH_ROLE_RE.search(title):
        return drop("not_tech")
    if NON_CS_ENGG_RE.search(title) and not ML_STRICT_RE.search(title) and not cfg.get("include_hardware"):
        return drop("not_cs")
    if NONTECH_DESIGN_RE.search(title) and not ML_RE.search(title) and not cfg.get("include_design"):
        return drop("not_tech")
    profile = cfg.get("profile") or DEFAULT_PROFILE
    core = [k for r in profile.get("roles", []) if r.get("weight", 0) >= 3 for k in r["keywords"]]
    if kw_regex(profile.get("avoid", [])).search(title) and not (core and kw_regex(core).search(title)):
        return drop("not_your_roles")
    role, role_label, weight, skills, rel_src = relevance(title, dept, desc, profile)
    if not role or weight < int(profile.get("min_weight", 2)):
        return drop("not_your_roles")
    field = {"ml": "ml", "data": "data"}.get(role, "swe")

    where = classify_location(job.get("locs") or [], job.get("remote"), job.get("country"))
    allowed = {"india", "remote-india", "remote-global", "remote-unclear"}
    if cfg.get("include_abroad"):
        allowed |= {"abroad", "remote-abroad"}
    if where not in allowed:
        return drop("location")
    if where == "remote-unclear" and (job.get("trust") == "list" or job.get("registry")) and not cfg.get("keep_unclear_remote_from_lists"):
        return drop("location")  # community lists are mostly US: a bare "Remote" there usually means US-only

    if cfg.get("drop_unpaid", True) and UNPAID_RE.search(full):
        return drop("unpaid_or_fee")

    exp = min_experience(full, early)
    fresher = bool(FRESHER_RE.search(full))
    student = bool(STUDENT_RE.search(full))
    junior = bool(JUNIOR_RE.search(title))
    years = batch_years(full)
    target = int(cfg.get("batch_year", 2028))
    degree_high = bool(DEGREE_HIGH_RE.search(full)) and not DEGREE_UG_RE.search(full)
    stipend = bool(STIPEND_RE.search(full))

    why = []
    kind_word = {"internship": "Internship", "apprenticeship": "Apprenticeship", "fellowship": "Fellowship",
                 "research": "Research position", "trainee": "Trainee / graduate program", "job": "Job"}[kind]
    why.append(kind_word)
    why.append(f"Fits your goal: {role_label}" + (" (from the description)" if rel_src == "description" else ""))
    if skills:
        why.append("Mentions your skills: " + ", ".join(skills[:6]))

    if exp is not None and exp >= 4:
        return drop("too_much_experience")
    if not early and not (fresher or junior or (exp is not None and exp <= 3)):
        return drop("unclear_seniority")

    if exp is not None and exp >= 2:
        label = "exp"
        why.append(f"Asks for {exp}+ years of experience")
    elif exp == 1:
        label = "stretch"
        why.append("Asks for about 1 year of experience")
    else:
        if early or fresher:
            label = "good"
            if fresher:
                why.append("Says freshers / no experience are fine")
            elif exp == 0:
                why.append("Asks for 0 years of experience")
            else:
                why.append("No work experience asked for")
        else:
            label = "stretch"
            why.append("Entry-level job; experience not stated")

    if student:
        why.append("Open to current students")
    if years:
        if target in years:
            why.append(f"Mentions the {target} batch")
        else:
            ys = "/".join(str(y) for y in years)
            why.append(f"Asks for the {ys} batch, not {target}")
            if label == "good":
                label = "stretch"
    if degree_high:
        why.append("Prefers Master's or PhD students")
        if label == "good":
            label = "stretch"
    if where == "remote-unclear":
        why.append("Remote: check which countries can apply")
    elif where == "remote-global":
        why.append("Remote, open internationally")
    elif where == "remote-india":
        why.append("Remote within India")
    if stipend:
        why.append("Mentions pay or stipend")

    score = {"good": 100, "stretch": 60, "exp": 25}[label]
    score += weight * 7 + min(len(skills), 5) * 2
    score += {"company": 12, "list": 8, "aggregator": 0}.get(job.get("trust"), 0)
    if years and target in years:
        score += 10
    if student:
        score += 4
    if stipend:
        score += 3
    posted = parse_time(job.get("posted"))
    if posted:
        age = (now_utc() - posted).days
        score -= min(30, max(0, age) // 3)

    loc_display = clip(", ".join(dict.fromkeys(x.strip() for x in (job.get("locs") or []) if x and x.strip())) or
                       {"remote-global": "Remote", "remote-india": "Remote (India)"}.get(where, ""), 90)
    return {
        "id": job["sid"], "title": clip(title, 140), "company": clip(job.get("company") or "", 80),
        "loc": loc_display, "where": where, "kind": kind, "field": field, "label": label, "why": why,
        "score": int(score), "url": job["url"], "source": job["source"], "trust": job.get("trust", "aggregator"),
        "posted": iso(posted) if posted else None, "exp": exp, "batch": years, "stipend": stipend,
        "role": role, "skills": skills[:8], "fit": "strong" if (weight >= 3 or len(skills) >= 3) else "good",
    }


# ---------------------------------------------------------------- sources
# Every source is one entry in radar_config.json -> "sources", picked by its "type".
# To add a feed, add an entry; to add a new kind of feed, write a function and register it in SOURCE_TYPES.
def _gh_raw(repo, branch, path):
    return f"https://raw.githubusercontent.com/{repo}/{branch}/{path.lstrip('/')}"


def _years():
    y = now_utc().year
    return (y, y + 1)


def _expand(text):
    """'Summer{Y}-Internships' -> this year's and next year's names."""
    if "{Y}" not in text:
        return [text]
    return [text.replace("{Y}", str(y)) for y in _years()]


def _first(obj, path):
    """Read a field by dotted path, e.g. 'company.name'. Lists of names are joined."""
    if isinstance(path, list):
        vals = [_first(obj, p) for p in path]
        return " ".join(str(v) for v in vals if v not in (None, "", []))
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    if isinstance(cur, list) and cur and all(isinstance(x, str) for x in cur):
        return cur
    return cur


def board_greenhouse(board, entry):
    region = entry.get("region", "us")
    host = "boards-api.eu.greenhouse.io" if region == "eu" else "boards-api.greenhouse.io"
    base = f"https://{host}/v1/boards/{urllib.parse.quote(board)}/jobs"
    light, keep = entry.get("light"), entry.get("_keep")
    data = get_json(base if light else base + "?content=true")
    out = []
    for j in data.get("jobs", []):
        locs = [(j.get("location") or {}).get("name", "")]
        for o in j.get("offices") or []:
            locs.append(o.get("location") or o.get("name") or "")
        dept = " ".join(d.get("name", "") for d in (j.get("departments") or []))
        item = {
            "sid": f"gh:{board}:{j.get('id')}", "title": j.get("title"), "company": j.get("company_name") or board,
            "locs": [x for x in locs if x], "remote": None, "country": None, "dept": dept,
            "desc": strip_html(j.get("content", "")), "url": j.get("absolute_url"),
            "posted": j.get("first_published") or j.get("updated_at"),
        }
        if light:
            # registry sweep: list without descriptions, then fetch the description only for likely matches
            if keep and not keep(item):
                continue
            try:
                item["desc"] = strip_html(get_json(f"{base}/{j.get('id')}", tries=1).get("content", ""))
            except Exception:
                pass
        out.append(item)
    return out


def board_lever(site, entry):
    data = None
    hosts = ("api.eu.lever.co", "api.lever.co") if entry.get("region") == "eu" else ("api.lever.co", "api.eu.lever.co")
    for host in hosts:
        try:
            data = get_json(f"https://{host}/v0/postings/{urllib.parse.quote(site)}?mode=json")
            break
        except NotFound:
            continue
    if data is None:
        raise NotFound(site)
    out = []
    for p in data if isinstance(data, list) else []:
        cat = p.get("categories") or {}
        locs = [cat.get("location") or ""] + list(cat.get("allLocations") or [])
        desc = " ".join([p.get("descriptionPlain") or "", p.get("additionalPlain") or ""] +
                        [strip_html(l.get("content", "")) + " " + (l.get("text") or "") for l in (p.get("lists") or [])])
        out.append({
            "sid": f"lv:{site}:{p.get('id')}", "title": p.get("text"), "company": entry.get("names", {}).get(site, site),
            "locs": [x for x in dict.fromkeys(locs) if x], "remote": (p.get("workplaceType") or "").lower() == "remote",
            "country": p.get("country"), "dept": f"{cat.get('department') or ''} {cat.get('team') or ''}",
            "kind_hint": cat.get("commitment") or "", "desc": desc, "url": p.get("hostedUrl"), "posted": p.get("createdAt"),
        })
    return out


def board_ashby(org, entry):
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(org)}")
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""]
        for s in j.get("secondaryLocations") or []:
            locs.append(s.get("location") or "")
        country = ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
        out.append({
            "sid": f"ab:{org}:{j.get('id')}", "title": j.get("title"), "company": entry.get("names", {}).get(org, org),
            "locs": [x for x in locs if x], "remote": bool(j.get("isRemote")) and (j.get("workplaceType") or "").lower() == "remote",
            "country": country, "dept": f"{j.get('department') or ''} {j.get('team') or ''}",
            "kind_hint": j.get("employmentType") or "", "desc": j.get("descriptionPlain") or strip_html(j.get("descriptionHtml")),
            "url": j.get("jobUrl"), "posted": j.get("publishedAt"),
        })
    return out


def board_smartrecruiters(company, entry):
    out, offset = [], 0
    while offset < 1000:
        data = get_json(f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(company)}/postings?limit=100&offset={offset}")
        content = data.get("content") or []
        for j in content:
            loc = j.get("location") or {}
            exp = (j.get("experienceLevel") or {}).get("label") or ""
            emp = (j.get("typeOfEmployment") or {}).get("label") or ""
            ident = (j.get("company") or {}).get("identifier") or company
            out.append({
                "sid": f"sr:{company}:{j.get('id')}", "title": j.get("name"), "company": (j.get("company") or {}).get("name") or company,
                "locs": [loc.get("fullLocation") or ", ".join(x for x in (loc.get("city"), loc.get("country")) if x)],
                "remote": bool(loc.get("remote")), "country": loc.get("country"),
                "dept": " ".join(filter(None, [(j.get("department") or {}).get("label"), (j.get("function") or {}).get("label")])),
                "kind_hint": f"{emp} {exp}", "desc": f"Experience level: {exp}. {emp}.",
                "url": f"https://jobs.smartrecruiters.com/{ident}/{j.get('id')}", "posted": j.get("releasedDate"),
            })
        offset += 100
        if offset >= int(data.get("totalFound") or 0) or not content:
            break
    return out


def board_recruitee(company, entry):
    data = get_json(f"https://{urllib.parse.quote(company)}.recruitee.com/api/offers/")
    out = []
    for j in data.get("offers", []):
        if j.get("status") not in (None, "published"):
            continue
        locs = [j.get("location") or ""] + [l.get("name") or "" for l in (j.get("locations") or [])]
        out.append({
            "sid": f"rc:{company}:{j.get('id')}", "title": j.get("title"), "company": j.get("company_name") or company,
            "locs": [x for x in dict.fromkeys(locs) if x], "remote": bool(j.get("remote")), "country": j.get("country_code"),
            "dept": j.get("department") or "", "kind_hint": j.get("employment_type_code") or "",
            "desc": f"{strip_html(j.get('description'))} {strip_html(j.get('requirements'))} experience: {j.get('experience_code') or ''}",
            "url": j.get("careers_url"), "posted": j.get("published_at") or j.get("created_at"),
        })
    return out


ADZUNA_ERRORS = {401: "Adzuna rejected the key: check the two secrets, or your free test calls may be used up",
                 403: "Adzuna refused the request: your plan's limit may be used up",
                 429: "Adzuna says too many requests this period: lower calls_per_run"}


def src_adzuna(entry, ctx):
    app_id, app_key = os.environ.get("ADZUNA_APP_ID", "").strip(), os.environ.get("ADZUNA_APP_KEY", "").strip()
    if not (app_id and app_key):
        raise SetupNeeded("not set up (optional): add ADZUNA_APP_ID and ADZUNA_APP_KEY as repository secrets")
    country = entry.get("country", "in")
    queries = entry.get("queries", [])
    per_run = max(0, int(entry.get("calls_per_run", 1)))
    state = ctx["state"].setdefault("adzuna", {"next": 0})
    if "used" not in state:  # older state had no counter: the first run (27 Nov 2026) used 2 calls
        state["used"] = 2 if state.get("last") else 0
    total = int(entry.get("total_calls", 0) or 0)  # 0 = no limit
    left = total - state["used"] if total else None
    last = parse_time(state.get("last"))
    every = float(entry.get("every_days", 15))
    budget = f"{left} of {total} free calls left" if total else f"{state['used']} calls used"
    start_on = parse_time(entry.get("start_date"))
    if start_on and now_utc() < start_on:
        raise NotDueYet(f"paused until {start_on.date().isoformat()} (start_date) to save calls; {budget}")
    if total and left <= 0:
        raise NotDueYet(f"all {total} free calls used ({state['used']}), so Adzuna is paused. Set enabled to false, or raise total_calls if your plan grew")
    if last and (now_utc() - last).total_seconds() < every * 86400 - 3600:
        raise NotDueYet(f"next search {(last + dt.timedelta(days=every)).date().isoformat()} (every {int(every)} days to save calls; {budget})")
    state["last"] = iso(now_utc())
    start = state.get("next", 0) % max(1, len(queries)) if queries else 0
    n = min(per_run, len(queries)) if left is None else min(per_run, len(queries), left)
    picked = [queries[(start + i) % len(queries)] for i in range(n)]
    state["next"] = (start + len(picked)) % max(1, len(queries))
    out, seen = [], set()
    for q in picked:
        params = {"app_id": app_id, "app_key": app_key, "results_per_page": entry.get("results_per_page", 50),
                  "max_days_old": entry.get("max_days_old", 30), "sort_by": "date", "content-type": "application/json"}
        if isinstance(q, dict):  # {"what": all of these words, "what_or": any of these words}
            params.update({k: v for k, v in q.items() if k in ("what", "what_or", "what_exclude", "where") and v})
        else:
            params["what"] = q
        state["used"] = state.get("used", 0) + 1  # count before calling: a failed call may still use the quota
        url = f"https://api.adzuna.com/v1/api/jobs/{country}/search/1?" + urllib.parse.urlencode(params)
        try:
            data = get_json(url, tries=1)
        except RuntimeError as e:
            code = int((re.search(r"HTTP (\d+)", str(e)) or [0, 0])[1] or 0)
            raise RuntimeError(ADZUNA_ERRORS.get(code, str(e)))
        for r in data.get("results", []):
            rid = str(r.get("id"))
            if rid in seen:
                continue
            seen.add(rid)
            loc = (r.get("location") or {}).get("display_name") or ""
            out.append({
                "sid": f"az:{rid}", "title": strip_html(r.get("title")), "company": (r.get("company") or {}).get("display_name") or "",
                "locs": [loc] if loc else ["India"], "remote": None, "country": "IN" if country == "in" else country,
                "dept": (r.get("category") or {}).get("label") or "", "desc": strip_html(r.get("description")),
                "url": r.get("redirect_url"), "posted": r.get("created"),
            })
        time.sleep(1.2)
    label = lambda q: " + ".join(f"{v}" for k, v in q.items() if k in ("what", "what_or")) if isinstance(q, dict) else q
    left_now = f"; {total - state['used']} of {total} free calls left" if total else ""
    ctx["note"] = (f"searched: {', '.join(map(label, picked))}" if picked else "no searches this run") + left_now
    return out


def src_remotive(entry, ctx):
    out, seen = [], set()
    for s in entry.get("searches", ["intern"]):
        data = get_json("https://remotive.com/api/remote-jobs?" + urllib.parse.urlencode({"search": s}))
        for j in data.get("jobs", []):
            jid = str(j.get("id"))
            if jid in seen:
                continue
            seen.add(jid)
            loc = j.get("candidate_required_location") or "Remote"
            out.append({
                "sid": f"rm:{jid}", "title": j.get("title"), "company": j.get("company_name") or "",
                "locs": [loc if REMOTE_RE.search(loc) else f"Remote ({loc})"], "remote": True, "country": None,
                "dept": j.get("category") or "", "kind_hint": j.get("job_type") or "", "desc": strip_html(j.get("description")),
                "url": j.get("url"), "posted": j.get("publication_date"),
            })
        time.sleep(2)
    return out


JSON_PRESETS = {
    # SimplifyJobs-style listings.json (also used by vanshb03 and other forks)
    "simplify": {"items": "", "id": "id", "title": "title", "company": "company_name", "locations": "locations",
                 "url": "url", "posted": "date_posted", "active": "active", "visible": "is_visible", "dept": "category",
                 "desc": ["terms", "degrees", "season"], "kind_hint": "intern"},
}


def _json_items(data, items):
    if items in (None, ""):
        return data if isinstance(data, list) else []
    if items == "values":
        return list(data.values()) if isinstance(data, dict) else []
    cur = data
    for part in items.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    return cur if isinstance(cur, list) else (list(cur.values()) if isinstance(cur, dict) else [])


def _map_json(data, entry, tag):
    f = dict(JSON_PRESETS.get(entry.get("preset"), {}))
    f.update(entry.get("fields", {}))
    out = []
    for j in _json_items(data, entry.get("items", f.get("items", ""))):
        if not isinstance(j, dict):
            continue
        if f.get("active") and not _first(j, f["active"]):
            continue
        if f.get("visible") and _first(j, f["visible"]) is False:
            continue
        locs = _first(j, f.get("locations", "location"))
        locs = locs if isinstance(locs, list) else ([str(locs)] if locs else [])
        desc = _first(j, f.get("desc", [])) if f.get("desc") else ""
        desc = " ".join(desc) if isinstance(desc, list) else (desc or "")
        jid = _first(j, f.get("id", "id")) or hashlib.sha1(json.dumps(j, sort_keys=True).encode()).hexdigest()[:12]
        out.append({
            "sid": f"{tag}:{jid}", "title": _first(j, f.get("title", "title")), "company": _first(j, f.get("company", "company")) or "",
            "locs": locs, "remote": None, "country": None, "dept": _first(j, f["dept"]) if f.get("dept") else "",
            "kind_hint": f.get("kind_hint", ""), "desc": strip_html(desc), "url": _first(j, f.get("url", "url")),
            "posted": _first(j, f.get("posted", "posted")),
        })
    return out


def _source_tag(entry):
    base = entry.get("tag") or re.sub(r"[^a-z0-9]+", "-", (entry.get("repo") or entry.get("url") or entry.get("name") or "src").lower())
    return base.strip("-")[:40]


def src_github_json(entry, ctx):
    """A JSON file inside a GitHub repo, e.g. SimplifyJobs listings.json. 'repo' may contain {Y}."""
    out, found = [], 0
    for repo in _expand(entry["repo"]):
        try:
            data = get_json(_gh_raw(repo, entry.get("branch", "main"), entry["path"]))
        except NotFound:
            continue
        found += 1
        out += _map_json(data, entry, "gj:" + re.sub(r"[^a-z0-9]+", "-", repo.lower()))
    if not found:
        raise NotFound(" or ".join(_expand(entry["repo"])))
    return out


def src_json_url(entry, ctx):
    """Any public JSON URL with a field map (for job APIs that need no key)."""
    return _map_json(get_json(entry["url"]), entry, "ju:" + _source_tag(entry))


MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
HREF_RE = re.compile(r'href=["\'](https?://[^"\']+)["\']', re.I)
HEADER_KEYS = {"company": r"^company|employer|organi[sz]ation", "title": r"^(role|position|title|job|opening)",
               "location": r"^locations?|^where", "link": r"^(posting|application|apply|link)", "age": r"^(age|date|posted)"}
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _cell_text(c):
    c = re.sub(r"(?i)<br\s*/?>|</br>", "; ", c)
    c = MD_LINK_RE.sub(lambda m: m.group(1), c)
    c = re.sub(r"\*\*|__|`", "", strip_html(c))
    return WS_RE.sub(" ", c).strip(" ;")


def _age_to_date(age, now):
    a = (age or "").strip().lower()
    m = re.fullmatch(r"(\d+)\s*(d|day|days|w|wk|weeks?|mo|mos|months?|h|hr|hours?)", a)
    if m:
        n, u = int(m.group(1)), m.group(2)
        days = n * 7 if u.startswith("w") else n * 30 if u.startswith("mo") else 0 if u.startswith("h") else n
        return iso(now - dt.timedelta(days=days))
    m = re.fullmatch(r"([a-z]{3})[a-z]*\s+(\d{1,2})(?:,?\s*(\d{4}))?", a)
    if m and m.group(1) in MONTHS:
        y = int(m.group(3)) if m.group(3) else now.year
        try:
            d = dt.datetime(y, MONTHS[m.group(1)], int(m.group(2)), tzinfo=dt.timezone.utc)
        except ValueError:
            return None
        if not m.group(3) and d > now + dt.timedelta(days=2):
            d = d.replace(year=y - 1)
        return iso(d)
    return None


def parse_markdown_tables(md, now):
    """Read job tables from a GitHub README-style markdown file. Handles HTML cells, '↳' (same company) and 🔒 (closed)."""
    rows, header, last_company = [], None, ""
    for line in md.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c or "--") for c in cells):
            continue
        if header is None:
            names = [_cell_text(c).lower() for c in cells]
            cols = {}
            for key, pat in HEADER_KEYS.items():
                for i, n in enumerate(names):
                    if re.search(pat, n) and i not in cols.values():
                        cols[key] = i
                        break
            header = cols if ("title" in cols and ("link" in cols or "company" in cols)) else {}
            last_company = ""
            continue
        if not header or len(cells) < len(header):
            continue
        get = lambda k: cells[header[k]] if k in header and header[k] < len(cells) else ""
        if "🔒" in line:
            continue
        company = _cell_text(get("company"))
        if company in ("↳", "") and last_company:
            company = last_company
        last_company = company
        link_cell = get("link") or get("title")
        urls = HREF_RE.findall(link_cell) + [u for _, u in MD_LINK_RE.findall(link_cell)]
        if not urls:
            continue
        rows.append({"company": company, "title": _cell_text(get("title")), "locs": [x.strip() for x in _cell_text(get("location")).split(";") if x.strip()],
                     "url": urls[0], "posted": _age_to_date(_cell_text(get("age")), now)})
    return rows


def src_github_markdown(entry, ctx):
    """Job tables in markdown files of a GitHub repo (speedyapply, Pitt CSC style READMEs)."""
    paths = entry["path"] if isinstance(entry["path"], list) else [entry["path"]]
    out, found, now = [], 0, now_utc()
    for repo in _expand(entry["repo"]):
        for path in paths:
            try:
                status, _ct, body = http_get(_gh_raw(repo, entry.get("branch", "main"), path))
            except Exception as e:
                raise RuntimeError(str(e))
            if status == 404:
                continue
            if status >= 400:
                raise RuntimeError(f"HTTP {status}")
            found += 1
            for r in parse_markdown_tables(body.decode("utf-8", "replace"), now):
                key = hashlib.sha1(r["url"].encode()).hexdigest()[:14]
                out.append({"sid": f"md:{key}", "title": r["title"], "company": r["company"], "locs": r["locs"], "remote": None,
                            "country": None, "dept": "", "kind_hint": entry.get("kind_hint", "intern"), "desc": "",
                            "url": r["url"], "posted": r["posted"]})
    if not found:
        raise NotFound(" or ".join(_expand(entry["repo"])))
    return out


def src_watch_links(entry, ctx):
    """Adds the pages linked from a markdown list (e.g. open-source programs) to the page watcher."""
    status, _ct, body = http_get(_gh_raw(entry["repo"], entry.get("branch", "main"), entry.get("path", "README.md")))
    if status == 404:
        raise NotFound(entry["repo"])
    if status >= 400:
        raise RuntimeError(f"HTTP {status}")
    wanted = [s.lower() for s in entry.get("sections", [])]
    section, pages = "", []
    for line in body.decode("utf-8", "replace").splitlines():
        h = re.match(r"^#{1,4}\s+(.*)", line)
        if h:
            section = h.group(1).lower()
            continue
        if wanted and not any(w in section for w in wanted):
            continue
        if line.strip().startswith("|"):
            m = MD_LINK_RE.search(line)
            if m:
                pages.append({"id": "w:" + re.sub(r"[^a-z0-9]+", "-", m.group(1).lower()).strip("-")[:40],
                              "name": _cell_text(m.group(1)), "url": m.group(2), "from": entry.get("name", entry["repo"])})
    ctx["pages"] = pages[: int(entry.get("max_pages", 30))]
    return []


def _wd_india_facets(nodes, param=None, found=None):
    """Find Workday facet values for India (country first, else city-level locations)."""
    found = [] if found is None else found
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        p = n.get("facetParameter") or param
        desc = str(n.get("descriptor") or "")
        if n.get("id") and INDIA_RE.search(desc):
            found.append((p, n["id"]))
        if isinstance(n.get("values"), list):
            _wd_india_facets(n["values"], p, found)
    return found


WD_DAYS_RE = re.compile(r"(\d+)\s*\+?\s*days?\s+ago", re.I)


def _wd_posted(text):
    t = (text or "").lower()
    if "today" in t:
        days = 0
    elif "yesterday" in t:
        days = 1
    else:
        m = WD_DAYS_RE.search(t)
        if not m or "30+" in t:
            return None
        days = int(m.group(1))
    return iso(now_utc() - dt.timedelta(days=days))


def board_workday(tenant, entry):
    """Workday career sites (big companies). Uses the site's own public job search, filtered to India."""
    site, host, wd = entry.get("site"), entry.get("host"), entry.get("wd")
    if not site:
        raise RuntimeError("Workday board needs a 'site'")
    if host:
        api, base = f"https://{host}/wday/cxs/{tenant}/{site}/jobs", f"https://{host}/recruiting/{tenant}/{site}"
    else:
        h = f"{tenant}.{wd or 'wd1'}.myworkdayjobs.com"
        api, base = f"https://{h}/wday/cxs/{tenant}/{site}/jobs", f"https://{h}/{site}"
    probe = post_json(api, {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
    hits = _wd_india_facets(probe.get("facets"))
    if not hits:
        return []  # no openings in India on this site
    country = [h for h in hits if "country" in str(h[0]).lower()]
    use = country or hits
    facets = {}
    for prm, vid in use:
        facets.setdefault(prm, []).append(vid)
    facets = dict([next(iter(facets.items()))])  # one facet parameter
    out, seen = [], set()
    for term in entry.get("terms", ["intern", "graduate", "trainee"]):
        for offset in range(0, 60, 20):
            data = post_json(api, {"appliedFacets": facets, "limit": 20, "offset": offset, "searchText": term})
            posts = data.get("jobPostings") or []
            for p in posts:
                path = p.get("externalPath") or ""
                if not path or path in seen:
                    continue
                seen.add(path)
                loc = p.get("locationsText") or "India"
                out.append({"sid": f"wd:{tenant}:{path.rsplit('/', 1)[-1][:60]}", "title": p.get("title"), "company": tenant,
                            "locs": [loc if INDIA_RE.search(loc) else f"{loc} (India)"], "remote": None, "country": "IN",
                            "dept": "", "desc": " ".join(x for x in (p.get("bulletFields") or []) if isinstance(x, str)),
                            "url": base + path, "posted": _wd_posted(p.get("postedOn"))})
            if len(posts) < 20:
                break
    return out


def src_amazon(entry, ctx):
    """Amazon's public job search (amazon.jobs), kept to India."""
    want = entry.get("country", "IND").upper()
    out = []
    for q in entry.get("queries", ["intern"]):
        for offset in range(0, int(entry.get("max_results", 600)), 100):
            data = get_json("https://www.amazon.jobs/en/search.json?" + urllib.parse.urlencode(
                {"base_query": q, "result_limit": 100, "offset": offset, "sort": "recent"}))
            jobs = data.get("jobs") or []
            for j in jobs:
                if (j.get("country_code") or "").upper() not in (want, want[:2]):
                    continue
                path = j.get("job_path") or ""
                posted = None
                for fmt in ("%B %d, %Y", "%Y-%m-%d"):
                    try:
                        posted = iso(dt.datetime.strptime(str(j.get("posted_date") or "").strip(), fmt).replace(tzinfo=dt.timezone.utc))
                        break
                    except ValueError:
                        continue
                out.append({"sid": f"amz:{j.get('id_icims') or path}", "title": j.get("title"), "company": "Amazon",
                            "locs": [", ".join(x for x in (j.get("city"), "India") if x)], "remote": None, "country": "IN",
                            "dept": j.get("job_category") or "",
                            "desc": strip_html(" ".join(str(j.get(k) or "") for k in ("description", "basic_qualifications", "preferred_qualifications"))),
                            "url": "https://www.amazon.jobs" + path if path else "https://www.amazon.jobs", "posted": posted})
            hits = data.get("hits")
            if len(jobs) < 100 or (isinstance(hits, int) and offset + len(jobs) >= hits):
                break
    return out


BOARD_TYPES = {
    "greenhouse": (board_greenhouse, "Greenhouse", "https://job-boards.greenhouse.io/{b}"),
    "lever": (board_lever, "Lever", "https://jobs.lever.co/{b}"),
    "ashby": (board_ashby, "Ashby", "https://jobs.ashbyhq.com/{b}"),
    "smartrecruiters": (board_smartrecruiters, "SmartRecruiters", "https://jobs.smartrecruiters.com/{b}"),
    "recruitee": (board_recruitee, "Recruitee", "https://{b}.recruitee.com"),
    "workday": (board_workday, "Workday", "https://{b}.myworkdayjobs.com"),
}
SOURCE_TYPES = {
    "adzuna": (src_adzuna, "aggregator", "https://www.adzuna.in"),
    "remotive": (src_remotive, "aggregator", "https://remotive.com"),
    "amazon": (src_amazon, "company", "https://www.amazon.jobs"),
    "github_json": (src_github_json, "list", None),
    "github_markdown": (src_github_markdown, "list", None),
    "json_url": (src_json_url, "aggregator", None),
    "watch_links": (src_watch_links, "list", None),
}


class SetupNeeded(Exception):
    pass


class NotDueYet(Exception):
    """A source that runs less often than daily (e.g. Adzuna weekly): its last results are reused."""
    pass


# ---------------------------------------------------------------- dedupe
CO_STOP = re.compile(r"\b(pvt|private|ltd|limited|inc|llp|llc|technologies|technology|tech|solutions|india|software|labs|corp|"
                     r"corporation|co|company|the|services|systems|group|global|international)\b")


def norm_company(c):
    c = re.sub(r"[^a-z0-9 ]", " ", (c or "").lower())
    return re.sub(r"\s+", "", CO_STOP.sub(" ", c))


def norm_title(t):
    t = re.sub(r"\([^)]*\)", " ", (t or "").lower())
    t = re.sub(r"\b20\d\d\b|summer|winter|fall|spring|internship|intern|remote|india|[^a-z0-9 ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


TRUST_RANK = {"company": 3, "list": 2, "aggregator": 1}


def dedupe(jobs):
    best = {}
    for j in jobs:
        k = "|".join((norm_company(j["company"]), norm_title(j["title"]), j["where"], j["kind"]))
        cur = best.get(k)
        if cur is None:
            j["alsoOn"] = []
            best[k] = j
            continue
        a, b = (cur, j) if TRUST_RANK.get(cur["trust"], 0) >= TRUST_RANK.get(j["trust"], 0) else (j, cur)
        a.setdefault("alsoOn", [])
        if b["source"] not in a["alsoOn"] and b["source"] != a["source"]:
            a["alsoOn"].append(b["source"])
        a["score"] = max(a["score"], b["score"])
        if not a.get("posted"):
            a["posted"] = b.get("posted")
        best[k] = a
    return list(best.values())


# ---------------------------------------------------------------- page watcher
VOLATILE_RE = re.compile(r"\b\d{1,2}:\d{2}(:\d{2})?\b|\b\d{5,}\b|\b(?:views?|visitors?)\s*:?\s*\d+", re.I)
SIGNAL_RE = rx(r"appl(y|ication)|deadline|last date|open|opens|registration|register|call for|announce|notification|"
               r"result|selected|shortlist|20(2[6-9]|3[0-1])|batch|eligib|stipend|portal")


def page_lines(text):
    out = []
    for raw in re.split(r"\n|(?<=[.!?])\s+(?=[A-Z])", text):
        line = WS_RE.sub(" ", raw).strip()
        if 25 <= len(line) <= 400:
            out.append(line)
    return out


def check_one_page(p, state, now):
    pid = re.sub(r"[^a-zA-Z0-9_-]", "_", p["id"])
    st = state.get(pid, {})
    res = {"id": p["id"], "name": p.get("name", p["id"]), "url": p["url"], "ok": False, "checked": iso(now),
           "changed": False, "changedAt": st.get("changedAt"), "lines": st.get("lines", [])}
    if p.get("from"):
        res["from"] = p["from"]
    try:
        status, ctype, body = http_get(p["url"], timeout=30)
        if status >= 400:
            raise RuntimeError(f"HTTP {status}")
        res["ok"] = True
        if "html" in ctype or "text" in ctype or not ctype:
            text = strip_html(body.decode("utf-8", "replace"))
            lines = page_lines(text)
            norm = [VOLATILE_RE.sub("#", l) for l in lines]
            h = hashlib.sha256("\n".join(norm).encode()).hexdigest()
        else:
            lines, norm = [], []
            h = hashlib.sha256(body).hexdigest()
        snap_path = os.path.join(PAGES_DIR, pid + ".txt")
        old_norm = set()
        if os.path.exists(snap_path):
            with open(snap_path, encoding="utf-8") as f:
                old_norm = set(f.read().splitlines())
        if st.get("hash") and h != st["hash"]:
            fresh = [l for l, n in zip(lines, norm) if n not in old_norm]
            signal = [l for l in fresh if SIGNAL_RE.search(l)]
            if fresh or not lines:
                res["changed"] = True
                res["changedAt"] = iso(now)
                res["lines"] = [clip(l, 180) for l in (signal or fresh)[:3]]
        st.update({"hash": h, "changedAt": res["changedAt"], "lines": res["lines"], "checked": iso(now)})
        if not st.get("first"):
            st["first"] = iso(now)
            res["baseline"] = True
        with open(snap_path, "w", encoding="utf-8") as f:
            f.write("\n".join(norm)[:300000])
    except Exception as e:  # keep going; report the problem
        res["error"] = clip(str(e), 120)
    return pid, st, res


def check_pages(pages, state, now):
    from concurrent.futures import ThreadPoolExecutor
    os.makedirs(PAGES_DIR, exist_ok=True)
    results = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for pid, st, res in pool.map(lambda p: check_one_page(p, state, now), pages):
            state[pid] = st
            results.append(res)
    return results


# ---------------------------------------------------------------- weekly issue
def md_text(s):
    """Text from job sites, made safe for a public GitHub issue: no @mentions, #links or markdown tricks."""
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    s = re.sub(r"([\\`*_\[\]<>|~])", r"\\\1", s)
    return s.replace("@", "@\u200b").replace("#", "#\u200b")


def md_url(u):
    u = str(u or "")
    return u.replace("(", "%28").replace(")", "%29").replace(" ", "%20") if SAFE_URL_RE.match(u) else "#"


def open_issue(out, new_jobs, changed_pages, problems):
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return "skipped (not running on GitHub)"
    if out.get("baseline"):
        new_jobs = sorted(out["jobs"], key=lambda j: -j["score"])
    good = [j for j in new_jobs if j["label"] == "good"]
    if not new_jobs and not changed_pages and not problems:
        return "skipped (nothing new)"
    day = out["generated"][:10]
    title = (f"Job radar {day}: first run, {len(new_jobs)} listings ({len(good)} good chance)" if out.get("baseline")
             else f"Job radar {day}: {len(new_jobs)} new ({len(good)} good chance)")
    owner, _, name = repo.partition("/")
    lines = [f"See every listing with filters and search: https://{owner.lower()}.github.io/{name}/ (needs GitHub Pages turned on).", ""]
    for lab, head in (("good", "Good chance"), ("stretch", "Stretch"), ("exp", "Needs experience")):
        items = [j for j in new_jobs if j["label"] == lab][:25]
        if items:
            lines.append(f"### {head}")
            for j in items:
                lines.append(f"- [{md_text(j['title'])}]({md_url(j['url'])}) · {md_text(j['company'])} · {md_text(j['loc'])}")
            lines.append("")
    if changed_pages:
        lines.append("### Official pages that changed")
        for p in changed_pages:
            lines.append(f"- [{md_text(p['name'])}]({md_url(p['url'])})" + (f": {md_text(p['lines'][0])}" if p.get("lines") else ""))
        lines.append("")
    if problems:
        lines.append("### Sources with problems")
        for s in problems:
            lines.append(f"- {md_text(s['name'])}: {md_text(s.get('error', ''))}")
    api = f"https://api.github.com/repos/{repo}/issues"
    try:
        for old in json.loads(urllib.request.urlopen(urllib.request.Request(
                api + "?state=open&per_page=50", headers={"User-Agent": UA, "Authorization": "Bearer " + token,
                                                           "Accept": "application/vnd.github+json"}), timeout=30).read() or b"[]"):
            if str(old.get("title", "")).startswith("Job radar ") and "pull_request" not in old:
                gh_api(f"{api}/{old['number']}", {"state": "closed"}, token, method="PATCH")
        gh_api(api, {"title": title, "body": "\n".join(lines)[:60000]}, token)
        return "opened"
    except Exception as e:
        return "failed: " + clip(str(e), 100)


# ---------------------------------------------------------------- main
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, obj, compact=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        if compact:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


LEGACY_KEYS = ("greenhouse", "lever", "ashby", "adzuna", "remotive", "simplify")


def source_entries(cfg):
    """The list of sources from the config (also accepts the older one-key-per-source layout)."""
    if cfg.get("sources"):
        return [e for e in cfg["sources"] if isinstance(e, dict) and e.get("enabled", True)]
    out = []
    for t in ("greenhouse", "lever", "ashby"):
        if cfg.get(t):
            out.append({"type": t, "boards": cfg[t]})
    if cfg.get("adzuna", {}).get("enabled", True) and "adzuna" in cfg:
        out.append(dict(cfg["adzuna"], type="adzuna", calls_per_run=cfg["adzuna"].get("calls_per_run", len(cfg["adzuna"].get("queries", [])))))
    if cfg.get("remotive", {}).get("enabled", True) and "remotive" in cfg:
        out.append(dict(cfg["remotive"], type="remotive"))
    if cfg.get("simplify", {}).get("enabled", True) and "simplify" in cfg:
        s = cfg["simplify"]
        for repo in s.get("repos", ["SimplifyJobs/Summer{Y}-Internships"]):
            out.append({"type": "github_json", "name": "SimplifyJobs internship list", "repo": repo, "branch": s.get("branch", "dev"),
                        "path": s.get("path", ".github/scripts/listings.json"), "preset": "simplify"})
    return out


def _board_id(b):
    """A board in a list can be a name ("stripe") or a dict ({"board": "nvidia", "wd": "wd5", "site": "..."})."""
    return (b.get("board") or b.get("tenant") or b.get("slug")) if isinstance(b, dict) else b


def board_key(ats, b, region=None):
    return f"{ats}:{str(b).lower()}:{region or ''}"


def make_quick_keep(cfg):
    """Cheap first look at a title + location, used before downloading full descriptions in the sweep."""
    profile = cfg.get("profile") or DEFAULT_PROFILE
    allowed = {"india", "remote-india", "remote-global"} | ({"abroad", "remote-abroad"} if cfg.get("include_abroad") else set())
    min_w = int(profile.get("min_weight", 2))
    avoid = kw_regex(profile.get("avoid", []))
    core = kw_regex([k for r in profile.get("roles", []) if r.get("weight", 0) >= 3 for k in r["keywords"]] or ["(none)"])

    def keep(item):
        title = (item.get("title") or "").strip()
        if not title:
            return False
        if classify_location(item.get("locs") or [], item.get("remote"), item.get("country")) not in allowed:
            return False
        if PHD_TITLE_RE.search(title) or DEGREE_TITLE_RE.search(title):
            return False
        kind = detect_kind(title, item.get("kind_hint", ""))
        if kind == "job" and SENIOR_RE.search(title):
            return False
        if (NONTECH_STRONG_RE.search(title) and not TECH_ROLE_RE.search(title)) or (avoid.search(title) and not core.search(title)):
            return False
        role, _l, weight, _s, _src = relevance(title, "", "", profile)
        if role:
            return weight >= min_w
        return kind != "job"  # vague early-career title ("Summer Intern"): let the description decide
    return keep


def load_registries(cfg, now):
    """Board lists kept by other trackers (read live, cached for a week). Returns (boards, health)."""
    regs = [r for r in cfg.get("registries", []) if r.get("enabled", True)]
    if not regs or not cfg.get("sweep", {}).get("enabled", True):
        return [], []
    cache = load_json(REGISTRY_CACHE_PATH, {})
    sig = json.dumps(regs, sort_keys=True)
    fresh = parse_time(cache.get("fetched"))
    if cache.get("sig") == sig and fresh and (now - fresh).days < int(cfg.get("sweep", {}).get("registry_refresh_days", 7)):
        return cache.get("boards", []), cache.get("health", [])
    boards, health = {}, []
    old = {b["key"]: b for b in cache.get("boards", [])}
    supported = set(BOARD_TYPES)
    for r in regs:
        h = {"name": r.get("name", "registry"), "link": r.get("link") or (f"https://github.com/{r['repo']}" if r.get("repo") else r.get("url")), "ok": False, "raw": 0, "registry": True}
        rows = []
        try:
            if r.get("format") == "zshah101":
                for x in get_json(r["url"]):
                    if x.get("ats") in supported and x.get("slug"):
                        rows.append({"ats": x["ats"], "board": x["slug"], "name": x.get("name"), "wd": x.get("wd"), "site": x.get("site"), "host": x.get("host")})
            elif r.get("format") == "career-ops":
                for ats in r.get("ats", ["greenhouse", "lever", "ashby"]):
                    if ats not in supported:
                        continue
                    for ch in "0123456789abcdefghijklmnopqrstuvwxyz":
                        st, _ct, body = http_get(_gh_raw(r["repo"], r.get("branch", "main"), f"{r.get('dir', 'employers/boards')}/{ats}/{ch}.ndjson"))
                        if st != 200:
                            continue
                        for line in body.decode("utf-8", "replace").splitlines():
                            try:
                                x = json.loads(line)
                            except ValueError:
                                continue
                            if x.get("retired") or not x.get("board"):
                                continue
                            row = {"ats": ats, "board": x["board"], "name": x.get("name"), "region": x.get("region") if x.get("region") == "eu" else None}
                            if ats == "workday":
                                parts = x["board"].split("/")
                                if len(parts) != 3:
                                    continue
                                row.update(board=parts[0], wd=parts[1], site=parts[2],
                                           host=f"{parts[1]}.myworkdaysite.com" if x.get("workday_host") == "site" else None)
                            rows.append(row)
            else:
                raise RuntimeError("unknown registry format: " + str(r.get("format")))
            for row in rows:
                row["key"] = board_key(row["ats"], row["board"], row.get("region"))
                boards.setdefault(row["key"], row)
            h.update(ok=True, raw=len(rows))
        except Exception as e:
            h["error"] = clip(str(e), 140)
            for k, b in old.items():  # keep last week's copy of this registry's boards
                boards.setdefault(k, b)
        health.append(h)
    out = sorted(boards.values(), key=lambda b: b["key"])
    write_json(REGISTRY_CACHE_PATH, {"fetched": iso(now), "sig": sig, "boards": out, "health": health}, compact=True)
    return out, health


def collect(cfg, state, carry):
    """Run every source and today's slice of the board sweep (in parallel).
    Returns (raw jobs, source health list, extra pages to watch)."""
    from concurrent.futures import ThreadPoolExecutor
    now = now_utc()
    tasks = []  # (name, link, trust, fn, meta)
    curated = set()
    for e in source_entries(cfg):
        t = e.get("type", "")
        if t in BOARD_TYPES:
            fn, label, link = BOARD_TYPES[t]
            for b in e.get("boards", []):
                bid = _board_id(b)
                meta = dict(e, **b) if isinstance(b, dict) else e
                curated.add(board_key(t, bid, meta.get("region")))
                tasks.append((f"{label} · {bid}", link.format(b=bid), e.get("trust", "company"), (lambda fn=fn, bid=bid, meta=meta: lambda ctx: fn(bid, meta))(), None))
        elif t in SOURCE_TYPES:
            fn, trust, link = SOURCE_TYPES[t]
            name = e.get("name") or {"adzuna": "Adzuna (India job search)", "remotive": "Remotive (remote jobs)"}.get(t) or e.get("repo") or e.get("url") or t
            link = e.get("link") or link or (f"https://github.com/{_expand(e['repo'])[-1]}" if e.get("repo") else e.get("url"))
            tasks.append((name, link, e.get("trust", trust), (lambda fn=fn, e=e: lambda ctx: fn(e, ctx))(), None))
        else:
            tasks.append((e.get("name") or f"Unknown source type '{t}'", "", "aggregator", None, None))

    # ---- the sweep: boards from other trackers' registries, each checked once every `days`, hot ones daily
    sw = cfg.get("sweep", {})
    reg_boards, reg_health = load_registries(cfg, now)
    bstate = state.setdefault("boards", {})
    days = max(1, int(sw.get("days", 7)))
    day_idx = now.date().toordinal() % days
    hot_days = int(sw.get("hot_days", 60))
    keep = make_quick_keep(cfg)
    todo, total_eligible = [], 0
    for b in reg_boards:
        k = b["key"]
        if k in curated or (b["ats"] == "workday" and not sw.get("workday", True)):
            continue
        total_eligible += 1
        st = bstate.get(k, {})
        if st.get("skip_until", "") > iso(now):
            continue
        hot = st.get("hot") and (now - (parse_time(st["hot"]) or now)).days <= hot_days
        if hot or int(hashlib.sha1(k.encode()).hexdigest()[:8], 16) % days == day_idx:
            todo.append((0 if hot else 1, b))
    todo.sort(key=lambda x: x[0])
    todo = [b for _h, b in todo][: int(sw.get("max_boards_per_run", 4000))]
    for b in todo:
        fn, label, link = BOARD_TYPES[b["ats"]]
        meta = dict(b, light=True, _keep=keep)
        tasks.append((f"{label} · {b['board']}", link.format(b=b["board"]), "company",
                      (lambda fn=fn, b=b, meta=meta: lambda ctx: [x for x in fn(b["board"], meta) if keep(x)])(), b))

    def work(task):
        name, link, trust, fn, sweep_board = task
        h = {"name": name, "link": link, "ok": False, "raw": 0}
        ctx = {"state": state, "pages": []}
        items = []
        if fn is None:
            h["error"] = "unknown source type: check the spelling of \"type\" in radar_config.json"
            return h, items, [], sweep_board
        try:
            items = fn(ctx)
            for it in items:
                it["_src"], it["source"], it["trust"] = name, name, trust
                if sweep_board:
                    it["_src"] = f"Board sweep · {sweep_board['ats']}"
                    it["registry"], it["_board"] = True, sweep_board["key"]
                    if sweep_board.get("name") and str(it.get("company", "")).lower() == str(sweep_board["board"]).lower():
                        it["company"] = sweep_board["name"]
            h.update(ok=True, raw=len(items))
            if ctx.get("note"):
                h["note"] = ctx["note"]
        except NotDueYet as e:
            h.update(ok=True, note=str(e), cached=True)
        except SetupNeeded as e:
            h.update(error=str(e), setup=True)
        except NotFound as e:
            h["notfound"] = True
            h["error"] = ("board not found (the company may have moved off this job board): remove it from radar_config.json"
                          if " · " in name else "not found: " + clip(str(e), 120))
        except Exception as e:
            h["error"] = clip(str(e), 160)
        return h, items, ctx["pages"], sweep_board

    raw, health, pages = [], [], []
    sweep_stats = {}
    with ThreadPoolExecutor(max_workers=int(sw.get("threads", cfg.get("parallel", 10)))) as pool:
        for h, items, pg, sb in pool.map(work, tasks):
            if sb is not None:
                # sweep board: remember results until its next check; circuit-breaker for broken boards
                k, st = sb["key"], bstate.setdefault(sb["key"], {})
                agg = sweep_stats.setdefault(sb["ats"], {"checked": 0, "failed": 0, "found": 0, "gone": 0})
                agg["checked"] += 1
                if h["ok"]:
                    st.pop("fails", None)
                    st["last"] = iso(now)
                    agg["found"] += len(items)
                    if items:
                        carry["boards"][k] = {"at": iso(now), "items": [dict(x, desc=(x.get("desc") or "")[:4000]) for x in items]}
                    else:
                        carry["boards"].pop(k, None)
                else:
                    agg["failed"] += 1
                    if h.get("notfound"):
                        st["skip_until"] = iso(now + dt.timedelta(days=30))
                        agg["gone"] += 1
                        carry["boards"].pop(k, None)
                    else:
                        st["fails"] = st.get("fails", 0) + 1
                        if st["fails"] >= 3:
                            st["skip_until"], st["fails"] = iso(now + dt.timedelta(days=14)), 0
                raw.extend(items)
                continue
            if h.get("cached"):
                items = [dict(x) for x in carry["sources"].get(h["name"], {}).get("items", [])]
                h["raw"] = len(items)
            elif h["ok"] and items and not pg:
                if h["name"].startswith("Adzuna"):
                    carry["sources"][h["name"]] = {"at": iso(now), "items": [dict(x, desc=(x.get("desc") or "")[:4000]) for x in items]}
            health.append(h)
            raw.extend(items)
            pages.extend(pg)
            if pg:
                h["raw"] = len(pg)
                h["note"] = f"{len(pg)} program pages added to the page check"
            print(f"  {'ok ' if h['ok'] else ('-- ' if h.get('setup') else 'ERR')} {h['name']}: {h.get('raw', 0)} {h.get('error', '') or h.get('note', '')}", flush=True)

    # boards not checked today: reuse what they had last time (dropped after 10 days without a check)
    scanned = {b["key"] for b in todo}
    stale = iso(now - dt.timedelta(days=days + 3))
    for k, rec in list(carry["boards"].items()):
        if k in scanned:
            continue
        if rec.get("at", "") < stale or k in curated:
            carry["boards"].pop(k, None)
            continue
        raw.extend(dict(x) for x in rec.get("items", []))
    for ats, agg in sorted(sweep_stats.items()):
        label = BOARD_TYPES[ats][1]
        n_all = sum(1 for b in reg_boards if b["ats"] == ats and b["key"] not in curated)
        health.append({"name": f"Board sweep · {ats}", "link": "", "ok": agg["checked"] > agg["failed"], "raw": agg["found"], "sweep": True,
                       "note": f"{agg['checked']} of {n_all} {label} boards checked today (each about every {days} days, busy ones daily)"
                               + (f"; {agg['failed']} failed" if agg["failed"] else "") + (f", {agg['gone']} gone" if agg["gone"] else "")})
    for rh in reg_health:
        health.append(dict(rh))
    return raw, health, pages


def run(cfg=None, watch=None, write=True):
    cfg = cfg if cfg is not None else load_json(CONFIG_PATH, {})
    watch = watch if watch is not None else (load_json(WATCH_PATH, []) + cfg.get("extra_watch_pages", []))
    now = now_utc()
    print("Job radar run", iso(now), flush=True)
    state = load_json(STATE_PATH, {})
    carry = load_json(CARRY_PATH, {})
    carry.setdefault("boards", {})
    carry.setdefault("sources", {})
    raw, health, extra_pages = collect(cfg, state, carry)
    seen_urls = {re.sub(r"^https?://(www\.)?|/+$", "", p["url"].lower()) for p in watch}
    for p in extra_pages:
        key = re.sub(r"^https?://(www\.)?|/+$", "", p["url"].lower())
        if key not in seen_urls:
            seen_urls.add(key)
            watch = watch + [p]

    stats = {}
    kept_by_src = {}
    jobs = []
    for r in raw:
        posted = parse_time(r.get("posted"))
        max_age = {"aggregator": cfg.get("aggregator_max_age_days", 45), "list": cfg.get("list_max_age_days", 150),
                   "company": cfg.get("company_max_age_days", 365)}.get(r.get("trust"))
        if max_age and posted and (now - posted).days > max_age:
            stats["too_old"] = stats.get("too_old", 0) + 1
            continue
        j = evaluate(r, cfg, stats)
        if j:
            jobs.append(j)
            kept_by_src[r["_src"]] = kept_by_src.get(r["_src"], 0) + 1
            if r.get("_board"):
                state.setdefault("boards", {}).setdefault(r["_board"], {})["hot"] = iso(now)  # check this board daily from now on
    for h in health:
        h["kept"] = kept_by_src.get(h["name"], 0)
    jobs = dedupe(jobs)

    seen = load_json(SEEN_PATH, {})
    baseline = not seen  # first run: nothing counts as "new" yet
    for j in jobs:
        rec = seen.get(j["id"])
        if not rec:
            rec = {"first": iso(now)}
            j["new"] = not baseline
        rec["last"] = iso(now)
        seen[j["id"]] = rec
        j["firstSeen"] = rec["first"]
    cutoff = now - dt.timedelta(days=200)
    seen = {k: v for k, v in seen.items() if (parse_time(v.get("last")) or now) >= cutoff}

    jobs.sort(key=lambda j: (-j["score"], -((parse_time(j.get("posted")) or now).timestamp())))
    jobs = jobs[: int(cfg.get("max_jobs", 700))]

    page_state = load_json(PAGES_STATE_PATH, {})
    pages = check_pages(watch, page_state, now) if watch else []

    new_jobs = [j for j in jobs if j.get("new")]
    out = {
        "app": "levelling-job-radar", "v": 1, "generated": iso(now), "batch": int(cfg.get("batch_year", 2028)),
        "baseline": baseline,
        "counts": {"total": len(jobs), "new": len(new_jobs),
                   "good": sum(1 for j in jobs if j["label"] == "good"),
                   "stretch": sum(1 for j in jobs if j["label"] == "stretch"),
                   "exp": sum(1 for j in jobs if j["label"] == "exp")},
        "sources": health, "dropped": stats, "jobs": jobs, "pages": pages,
    }
    problems = [h for h in health if not h["ok"] and not h.get("setup")]
    print(f"Sources: {sum(1 for h in health if h['ok'])} ok, {len(problems)} with problems", flush=True)
    changed = [p for p in pages if p.get("changed")]
    prev = load_json(OUT_PATH, None)
    if not any(h["ok"] and h.get("raw") for h in health if not h.get("setup")) and prev and prev.get("jobs"):
        # every source failed (GitHub network trouble?): keep last week's list instead of wiping it
        prev.update({"failedRun": iso(now), "sources": health, "pages": pages or prev.get("pages", [])})
        out = prev
        print("All sources failed: kept the previous job list.", flush=True)
    if write:
        if cfg.get("weekly_issue", True) and not out.get("failedRun"):
            last_issue = parse_time(state.get("issue_last"))
            every = float(cfg.get("issue_every_days", 7))
            if last_issue and (now - last_issue).total_seconds() < every * 86400 - 3600:
                out["issue"] = f"next summary {(last_issue + dt.timedelta(days=every)).date().isoformat()}"
            else:
                since = state.get("issue_last") or ""
                week_new = [j for j in jobs if since and j.get("firstSeen", "") > since] if since else new_jobs
                week_pages = [p for p in pages if p.get("changedAt") and p["changedAt"] > since] if since else changed
                out["issue"] = open_issue(out, week_new, week_pages, problems)
                if out["issue"] == "opened" or out["issue"].startswith("skipped (nothing"):
                    state["issue_last"] = iso(now)
        write_json(OUT_PATH, out, compact=True)
        write_json(SEEN_PATH, seen)
        write_json(PAGES_STATE_PATH, page_state)
        write_json(STATE_PATH, state)
        write_json(CARRY_PATH, carry, compact=True)
        with open(os.path.join(ROOT, "state", "last_run.txt"), "w", encoding="utf-8") as f:
            f.write(iso(now) + "\n")
    print(f"Done: {len(jobs)} listings ({len(new_jobs)} new), {len(changed)} pages changed, "
          f"{len(problems)} source problems. Dropped: {stats}", flush=True)
    return out


if __name__ == "__main__":
    run()
    sys.exit(0)
