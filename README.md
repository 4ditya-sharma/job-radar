# 🛰️ Job Radar

**Internships, apprenticeships and entry-level tech roles in India or remote, checked every morning and labelled for freshers.**

### 👉 [See today's jobs](https://4ditya-sharma.github.io/job-radar/) · ⭐ Star this repo if it helps you

[![Job Radar: today's listings with filters and labels](screenshot.png)](https://4ditya-sharma.github.io/job-radar/)

## Why

Most internship trackers on GitHub list US roles. Job Radar keeps only roles in **India or remote** that a student **with no work experience** can realistically get, and says on each listing how good your chances are.

## What it does

- **Every morning** (about 7:45 am India time) a small Python program runs free on GitHub Actions. No server, no login.
- **It reads 20,000+ company job boards** through their public APIs: Greenhouse, Lever, Ashby, SmartRecruiters, Recruitee, Workday and Amazon. Each board is checked about once a week in daily slices, and boards that had a match are checked daily.
- **It also reads** the popular GitHub internship lists (SimplifyJobs, vanshb03, speedyapply, zshah101) and remote-job boards.
- **It keeps** ML/AI, data and software roles that are internships, apprenticeships, trainee programs, research roles or entry level, in India or open to remote work from India.
- **It drops** senior roles, non-tech and non-CS engineering roles, Master's/PhD/MBA-only roles, unpaid internships and anything that charges a fee.
- **It saves** the list as [`data/jobs.json`](https://github.com/4ditya-sharma/job-radar/blob/radar-data/data/jobs.json) on the separate `radar-data` branch (replaced every run, so `main` holds only code), which the [job board page](https://4ditya-sharma.github.io/job-radar/) shows with filters and search.

Each listing gets a label:

| Label | Meaning |
|---|---|
| 🟢 Good chance | No work experience asked, and nothing rules out current students |
| 🟠 Stretch | About 1 year asked, a specific batch, or Master's preferred |
| ⚪ Needs experience | 2+ years asked |

The labels come from simple rules on the posting's text, tuned for a B.Tech student graduating in 2028. Always read the posting before you apply.

## Run your own copy

Want it tuned to your own roles, skills and batch?

1. **Fork** this repo (top right).
2. In your fork, open the **Actions** tab and press **I understand my workflows, go ahead and enable them**.
3. Edit **`radar_config.json`** (pencil icon): set `batch_year`, and under `profile` the roles and skills you want. Commit.
4. **Actions → Job radar → Run workflow.** The first run takes 5–15 minutes. After that it runs every morning by itself.
5. For your own job board page: **Settings → Pages → Deploy from a branch → `main` / root → Save**. It appears at `https://YOUR-NAME.github.io/job-radar/` a minute later.

Optional: India-wide search through [Adzuna](https://developer.adzuna.com/). Add `ADZUNA_APP_ID` and `ADZUNA_APP_KEY` under **Settings → Secrets and variables → Actions**. Never put keys in a file: this repo is public, Secrets are not.

More detail is in [`SETUP.txt`](SETUP.txt).

## Files

| File | What it is |
|---|---|
| `radar.py` | The radar (Python standard library only) |
| `radar_config.json` | Settings: sources, your profile, filters |
| `.github/workflows/radar.yml` | The daily schedule (`radar-workflow.yml` is a copy) |
| `index.html` | The job board page |
| `radar-data` branch | The output: `data/jobs.json` (today's listings) and `state/` (what the radar remembers), replaced every run |

## Thanks

Company board lists from [zshah101](https://github.com/zshah101/Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships) (MIT) and the [career-ops](https://github.com/career-ops-hq/career-ops) employer registry (CC BY 4.0). Internship lists by [SimplifyJobs](https://github.com/SimplifyJobs/Summer2027-Internships), [vanshb03](https://github.com/vanshb03/Summer2027-Internships) and [speedyapply](https://github.com/speedyapply/2027-SWE-College-Jobs). Every listing links to the original posting. Not affiliated with any company listed.

Made by [4ditya-sharma](https://github.com/4ditya-sharma).
