# Luno & Shares Analyser (MYR)

A shareable page that ranks every coin on Luno (in MYR), plus US shares and Bursa Malaysia shares,
with scores, risk, news and a short-term trade plan.

- `index.html` is the website.
- `scripts/fetch_data.py` downloads fresh data. Edit the share lists at the top of this file.
- `.github/workflows/update-data.yml` runs the script every hour on GitHub.
- `data/` holds the downloaded data (the workflow rewrites it).

## Setup (once)
1. Make a **public** repository and upload all these files (keep the folder structure).
2. Settings > Secrets and variables > Actions > **New repository secret**:
   - `COINGECKO_KEY` (free demo key from coingecko.com/en/api)
   - `FINNHUB_KEY` (free key from finnhub.io; only needed for US shares)
3. Settings > Actions > General > Workflow permissions > **Read and write permissions** > Save.
4. Actions tab > **Update data** > **Run workflow**. Wait a few minutes.
5. Settings > Pages > Source: **Deploy from a branch**, branch **main**, folder **/ (root)** > Save.
6. Your link is `https://YOUR-NAME.github.io/REPO-NAME/`.

Budget, risk settings and holdings are saved in each visitor's own browser. Not financial advice.
