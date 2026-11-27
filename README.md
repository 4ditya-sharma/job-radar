# Job radar

A daily check for internships, apprenticeships, fellowships, research roles and entry-level tech jobs in India or remote, labelled for a 2028-batch B.Tech student with no work experience yet. It feeds the **🛰️ Job radar** tab of the Levelling System app.

- **Runs:** every day 02:17 UTC (07:47 India time), or on demand from **Actions → Job radar → Run workflow**.
- **Discovery sweep:** reads the board registries other trackers keep (zshah101's `data/companies.json`, career-ops' `employers/boards`), checks each of those ~20,000 company boards about once a week in daily slices (boards with a match daily), and keeps India/remote roles that fit your profile. Broken boards are skipped automatically.
- **Output:** `data/jobs.json` (read by the app) and an issue once a week summarising the week's new listings.
- **Sources (all set in `radar_config.json` → `sources`, one entry per feed):** public company job-board APIs (Greenhouse, Lever, Ashby, SmartRecruiters, Recruitee), community internship lists on GitHub (speedyapply, SimplifyJobs, vanshb03, zshah101), Remotive, Adzuna India search (optional key, used sparingly), plus a change check on each program's official page (`watch_pages.json`) and on open-source program pages (deepanshu1422's list).
- **Relevance:** `profile` in the settings decides which roles count: ML/AI first, then data and software. Each listing shows which of your skills it mentions.
- **Settings:** `radar_config.json`. Setup steps: `SETUP.txt`. The schedule is `.github/workflows/radar.yml` (a copy ships as `radar-workflow.yml`).

Each listing gets a label:

| Label | Meaning |
|---|---|
| Good chance | No work experience asked, and nothing rules out your batch |
| Stretch | About 1 year asked, a different batch, or Master's/PhD preferred |
| Needs experience | 2–3 years asked |

It drops senior roles, roles outside your profile, non-CS engineering roles, Master's/PhD/MBA-only roles, unpaid internships and anything that charges a fee. The labels come from simple rules, so read the post before you apply.

Credits: several company board names were checked against the [career-ops](https://github.com/career-ops-hq/career-ops) employer registry (CC BY 4.0).
