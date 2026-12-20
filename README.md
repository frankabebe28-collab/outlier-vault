# Outlier Vault

English educational long-form YouTube videos from the last 6 months that got **5x+** their channel's usual views.

- Site: `docs/` (GitHub Pages)
- Collector: `collect.py`, run by `.github/workflows/collect.yml`
- Schedule: every day while filling up (until 4,000 outliers or 21 days), then once a week on Mondays. "Run workflow" with *force* runs it any day.
- Outlier score = video views / median views of the channel's recent long videos (videos at least a week old).
- Rules: long-form (over 3 min), English, 5,000+ views, not gaming/music/entertainment/comedy/sports/news/film/travel/autos/pets.
- Niches and search terms: `seeds.json` (edit to add more).
- Needs the repo secret `YT_API_KEY` (YouTube Data API v3, free quota, about 9,000 units used per run).
