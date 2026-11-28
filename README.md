# Open source contributions

A static showcase of one developer's open source work, rebuilt every day from public data:

- **Free plugins on WordPress.org** where the user is a listed contributor, with active installs and ratings.
- **Pull requests merged** into other people's projects, grouped by project.
- **Own public repositories**.

Live page: https://miyanialkesh7.github.io/contributions/

## How it works

`scripts/build.py` uses only the Python standard library. It reads the public GitHub API and the public WordPress.org plugin directory API, then writes `site/index.html`, `site/badge.svg` and `site/profile-block.md`. A GitHub Action runs it daily and publishes `site/` with GitHub Pages.

Everything that comes from GitHub or WordPress.org (pull request titles, descriptions, names) is HTML-escaped before it is written into the page. The page has no JavaScript and makes no third-party requests except for the avatar image.

Only **public** data is used. Pull requests in private repositories are not counted.

## Use it for your own profile

1. Fork this repository.
2. In **Settings → Pages**, set the source to **GitHub Actions**.
3. In the workflow or your shell, set `GITHUB_USER` (your GitHub login) and `WPORG_USER` (your WordPress.org username, or leave it unset if you have none).
4. Run the **Build and deploy the showcase** workflow once.

To try it locally: `GITHUB_USER=you WPORG_USER=you python3 scripts/build.py`. It uses `GITHUB_TOKEN` if set, otherwise `gh auth token`.

## Notes

- The "themes" chips (security, coding standards, translation and so on) come from keywords in pull request titles, so they are a rough guide.
- WordPress.org reports active installs as a lower bound (for example 4,000+), and the combined figure adds those lower bounds.

## Licence

MIT. See [LICENSE](LICENSE).
