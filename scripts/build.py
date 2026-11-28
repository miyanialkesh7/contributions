#!/usr/bin/env python3
"""Build a static open-source contribution showcase from public GitHub data.

Reads every pull request a GitHub user has had merged (public repositories only),
then writes:

  data/contributions.json   the raw data the page is built from (pull requests, own repos, WordPress.org plugins)
  data/pr-cache.json        per-PR line counts, cached because merged PRs never change
  site/index.html           the showcase page (no JavaScript, no external requests but the avatar)
  site/badge.svg            a small "merged PRs" badge
  site/profile-block.md     a Markdown summary block a profile README can pull in

Usage:  GITHUB_TOKEN=... python3 scripts/build.py            (or it falls back to `gh auth token`)
Config: set GITHUB_USER to override the default user.

Only the Python standard library is used. Every string that comes from GitHub (PR titles,
repo descriptions, names) is HTML-escaped before it is written to the page.
"""
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USER = os.environ.get('GITHUB_USER', 'miyanialkesh7')
WPORG_USER = os.environ.get('WPORG_USER', 'alkesh7')  # WordPress.org username (public plugin directory)
SITE_URL = os.environ.get('SITE_URL', f'https://{USER}.github.io/contributions/')
API = 'https://api.github.com'

THEMES = [  # (label, regex on the PR title). First match wins, so order matters.
    ('Security', r'security|harden|sanitiz|escap|nonce|capabilit|injection|traversal|xss|csrf|vulnerab|permission|authori[sz]'),
    ('Coding standards & Plugin Check', r'phpcs|wpcs|plugin check|coding standard|phpstan|lint|docblock|phpdoc|static analysis'),
    ('Translation', r'i18n|translat|text domain|translators|internationali|localis|localiz'),
    ('Compatibility', r'compat|tested up to|wordpress \d|wp \d|php ?[78]|deprecat'),
    ('CI & tooling', r'\bci\b|workflow|github action|pipeline|release|build|composer'),
]


def token():
    t = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN')
    if t:
        return t
    try:
        return subprocess.run(['gh', 'auth', 'token'], capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        sys.exit('No GITHUB_TOKEN set and `gh auth token` is not available.')


TOKEN = token()


def api(path, retries=3):
    req = urllib.request.Request(API + path, headers={
        'Authorization': f'Bearer {TOKEN}', 'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'contributions-showcase'})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (403, 429) and attempt < retries - 1:
                time.sleep(2 + attempt * 5)
                continue
            if e.code in (404, 451):
                return None
            raise
    return None


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return default


def search_merged():
    items, page = [], 1
    q = urllib.parse.quote(f'author:{USER} type:pr is:merged is:public')
    while page <= 10:
        data = api(f'/search/issues?q={q}&per_page=100&page={page}&sort=created&order=desc')
        batch = (data or {}).get('items', [])
        items += batch
        if len(batch) < 100:
            break
        page += 1
        time.sleep(2)  # the search API is rate limited separately
    return items


def count(query):
    data = api('/search/issues?per_page=1&q=' + urllib.parse.quote(query))
    return (data or {}).get('total_count', 0)


def wporg_plugins():
    """Plugins in the public WordPress.org directory that list WPORG_USER as a contributor."""
    q = ('https://api.wordpress.org/plugins/info/1.2/?action=query_plugins'
         f'&request[author]={urllib.parse.quote(WPORG_USER)}&request[per_page]=100'
         '&request[fields][active_installs]=1&request[fields][short_description]=1&request[fields][contributors]=1')
    req = urllib.request.Request(q.replace('[', '%5B').replace(']', '%5D'), headers={'User-Agent': 'contributions-showcase'})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
    except Exception as e:  # the directory API is best-effort: the page still builds without it
        print('WordPress.org API unavailable:', e, file=sys.stderr)
        return []
    out = []
    for p in data.get('plugins', []):
        if WPORG_USER not in (p.get('contributors') or {}):
            continue
        out.append({'name': html.unescape(p.get('name', '')), 'slug': p['slug'],
                    'installs': int(p.get('active_installs') or 0),
                    'rating': round((p.get('rating') or 0) / 20, 1), 'ratings': int(p.get('num_ratings') or 0),
                    'description': html.unescape(re.sub(r'<[^>]+>', '', p.get('short_description') or '')),
                    'version': p.get('version', ''), 'updated': (p.get('last_updated') or '')[:10]})
    out.sort(key=lambda p: (-p['installs'], p['name'].lower()))
    return out


def own_repos():
    """Public, non-fork repositories owned by USER."""
    repos, page = [], 1
    while page <= 5:
        batch = api(f'/users/{USER}/repos?type=owner&per_page=100&page={page}&sort=pushed') or []
        repos += batch
        if len(batch) < 100:
            break
        page += 1
    out = [{'name': r['full_name'], 'description': r.get('description') or '', 'stars': r['stargazers_count'],
            'language': r.get('language') or '', 'license': (r.get('license') or {}).get('spdx_id') or '',
            'pushed': (r.get('pushed_at') or '')[:10]}
           for r in repos if not r['fork'] and not r['private'] and not r.get('archived')]
    out.sort(key=lambda r: (-r['stars'], r['pushed']), reverse=False)
    return out


def theme_of(title):
    for label, rx in THEMES:
        if re.search(rx, title, re.I):
            return label
    return 'Fixes & features'


def compact(n):
    return f'{n / 1000:.1f}k'.replace('.0k', 'k') if n >= 1000 else str(n)


def esc(s):
    return html.escape(str(s or ''), quote=True)


def main():
    (ROOT / 'data').mkdir(exist_ok=True)
    (ROOT / 'site').mkdir(exist_ok=True)
    profile = api(f'/users/{USER}') or {}
    pr_cache = load_json(ROOT / 'data/pr-cache.json', {})
    repo_info = {}
    prs = []
    for it in search_merged():
        repo = it['repository_url'].split('/repos/')[1]
        num = it['number']
        key = f'{repo}#{num}'
        if key not in pr_cache:
            d = api(f'/repos/{repo}/pulls/{num}') or {}
            pr_cache[key] = {'additions': d.get('additions', 0), 'deletions': d.get('deletions', 0),
                             'files': d.get('changed_files', 0), 'merged_at': d.get('merged_at') or it.get('closed_at')}
        if repo not in repo_info:
            r = api(f'/repos/{repo}') or {}
            repo_info[repo] = {'stars': r.get('stargazers_count', 0), 'description': r.get('description') or '',
                               'language': r.get('language') or '', 'archived': bool(r.get('archived')),
                               'own': repo.split('/')[0].lower() == USER.lower()}
        c = pr_cache[key]
        prs.append({'repo': repo, 'number': num, 'title': it['title'], 'url': it['html_url'],
                    'merged_at': c['merged_at'], 'additions': c['additions'], 'deletions': c['deletions'],
                    'files': c['files'], 'theme': theme_of(it['title'])})

    open_prs = count(f'author:{USER} type:pr is:open is:public')
    plugins = wporg_plugins()
    repos = own_repos()
    Path(ROOT / 'data/pr-cache.json').write_text(json.dumps(pr_cache, indent=1, sort_keys=True))

    by_repo = defaultdict(list)
    for p in prs:
        by_repo[p['repo']].append(p)
    for v in by_repo.values():
        v.sort(key=lambda p: p['merged_at'] or '', reverse=True)
    projects = []
    for repo, lst in by_repo.items():
        info = repo_info[repo]
        projects.append({'repo': repo, **info, 'prs': lst, 'merged': len(lst),
                         'additions': sum(p['additions'] for p in lst), 'deletions': sum(p['deletions'] for p in lst)})
    projects.sort(key=lambda p: (-p['merged'], -p['stars'], p['repo']))

    external = [p for p in projects if not p['own']]
    dates = sorted(p['merged_at'] for p in prs if p['merged_at'])
    themes = defaultdict(int)
    for p in prs:
        themes[p['theme']] += 1
    summary = {
        'user': USER, 'name': profile.get('name') or USER, 'avatar': profile.get('avatar_url', ''),
        'bio': (profile.get('bio') or '').replace('\r', ' ').replace('\n', ' ').strip(),
        'merged': len(prs), 'projects': len(projects), 'external_projects': len(external),
        'lines': sum(p['additions'] + p['deletions'] for p in prs), 'open': open_prs,
        'since': dates[0][:7] if dates else '', 'last': dates[-1][:10] if dates else '',
        'themes': dict(sorted(themes.items(), key=lambda kv: -kv[1])),
        'plugins': len(plugins), 'installs': sum(p['installs'] for p in plugins),
        'repos': len(repos), 'wporg_user': WPORG_USER,
        'generated': datetime.now(timezone.utc).strftime('%Y-%m-%d'),
    }
    (ROOT / 'data/contributions.json').write_text(json.dumps({'summary': summary, 'projects': projects, 'plugins': plugins, 'repos': repos}, indent=1))
    (ROOT / 'site').mkdir(exist_ok=True)
    (ROOT / 'site/index.html').write_text(render_page(summary, projects, plugins, repos))
    (ROOT / 'site/badge.svg').write_text(render_badge(summary['merged']))
    (ROOT / 'site/profile-block.md').write_text(render_markdown(summary, projects, plugins))
    print(f"{summary['plugins']} WordPress.org plugins ({summary['installs']:,} active installs), {summary['repos']} own repos")
    print(f"{summary['merged']} merged PRs in {summary['projects']} projects "
          f"({summary['external_projects']} not owned by {USER}), {summary['lines']:,} lines, {open_prs} open")


# ---------------------------------------------------------------- rendering

CSS = """
:root{color-scheme:light dark;--bg:#f6f7f9;--card:#fff;--ink:#14171c;--mute:#5b6472;--line:#e3e6eb;--accent:#2457d6;--accent-ink:#fff;--chip:#eef2fb;--good:#0f7a3a}
@media (prefers-color-scheme:dark){:root{--bg:#0e1116;--card:#161b22;--ink:#e8ecf2;--mute:#9aa4b2;--line:#262d38;--accent:#6e9bff;--accent-ink:#0e1116;--chip:#1c2433;--good:#4cc27f}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}a:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
.wrap{max-width:980px;margin:0 auto;padding:clamp(20px,5vw,48px) clamp(16px,4vw,32px) 64px}
.hero{display:flex;gap:20px;align-items:center;flex-wrap:wrap}
.hero img{width:96px;height:96px;border-radius:50%;border:3px solid var(--card);box-shadow:0 0 0 1px var(--line)}
h1{margin:0;font-size:clamp(26px,5vw,36px);line-height:1.15;letter-spacing:-.02em}
.handle{color:var(--mute);margin:2px 0 0}.bio{margin:10px 0 0;max-width:60ch;color:var(--mute)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:28px 0 8px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px}
.stat b{display:block;font-size:30px;line-height:1.1;letter-spacing:-.02em}.stat span{color:var(--mute);font-size:13px}
.note{color:var(--mute);font-size:13px;margin:8px 0 0}
h2{font-size:20px;margin:40px 0 14px;letter-spacing:-.01em}
.chips{display:flex;flex-wrap:wrap;gap:8px;padding:0;margin:0;list-style:none}
.chip{background:var(--chip);border:1px solid var(--line);border-radius:999px;padding:5px 12px;font-size:14px}.chip b{margin-left:4px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px}
.top{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;display:block;color:inherit}
.top:hover{border-color:var(--accent);text-decoration:none}.top strong{display:block;font-size:15px;word-break:break-word}.top small{color:var(--mute)}
.proj{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin:0 0 14px}
.proj header{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:baseline}
.proj h3{margin:0;font-size:17px;word-break:break-word}.meta{color:var(--mute);font-size:13px}
.desc{margin:6px 0 10px;color:var(--mute);font-size:14px}
.mine{font-size:13px;color:var(--ink)}.mine .add{color:var(--good)}.mine .del{color:#c0392b}
ul.prs{list-style:none;margin:10px 0 0;padding:0}
ul.prs li{display:flex;gap:10px;justify-content:space-between;padding:7px 0;border-top:1px solid var(--line);font-size:14px}
ul.prs .t{min-width:0;overflow-wrap:anywhere}ul.prs .d{color:var(--mute);white-space:nowrap;font-size:12px;text-align:right}
details>summary{cursor:pointer;color:var(--accent);font-size:14px;margin-top:8px;list-style:none}
details>summary::-webkit-details-marker{display:none}
.plugins{display:grid;grid-template-columns:repeat(auto-fill,minmax(290px,1fr));gap:12px}
.plug{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;display:flex;flex-direction:column;gap:6px}
.plug h3{margin:0;font-size:16px;line-height:1.3;overflow-wrap:anywhere}.plug p{margin:0;color:var(--mute);font-size:14px;flex:1}
.plug .row{display:flex;justify-content:space-between;gap:8px;font-size:13px;color:var(--mute);flex-wrap:wrap}.plug .row b{color:var(--ink)}
.rating{color:#b7791f}@media (prefers-color-scheme:dark){.rating{color:#e0b341}}
footer{margin-top:40px;color:var(--mute);font-size:13px}
@media (max-width:520px){ul.prs li{flex-direction:column;gap:2px}ul.prs .d{text-align:left}}
@media print{body{background:#fff}.proj,.stat,.top{break-inside:avoid}}
"""


def pr_li(p):
    a, d = p['additions'], p['deletions']
    return (f'<li><span class="t"><a href="{esc(p["url"])}">{esc(p["title"])}</a></span>'
            f'<span class="d">#{p["number"]} · {esc((p["merged_at"] or "")[:10])} · +{a:,}/−{d:,}</span></li>')


def project_html(pr):
    own = ' · own project' if pr['own'] else ''
    lang = f' · {esc(pr["language"])}' if pr['language'] else ''
    stars = f'★ {compact(pr["stars"])}' if pr['stars'] else '★ 0'
    shown, rest = pr['prs'][:5], pr['prs'][5:]
    more = ''
    if rest:
        more = (f'<details><summary>Show {len(rest)} more merged pull request{"s" if len(rest) != 1 else ""}</summary>'
                f'<ul class="prs">{"".join(pr_li(p) for p in rest)}</ul></details>')
    desc = f'<p class="desc">{esc(pr["description"])}</p>' if pr['description'] else ''
    return (f'<article class="proj"><header><h3><a href="https://github.com/{esc(pr["repo"])}">{esc(pr["repo"])}</a></h3>'
            f'<span class="meta">{stars}{lang}{own}</span></header>{desc}'
            f'<div class="mine"><b>{pr["merged"]}</b> merged pull request{"s" if pr["merged"] != 1 else ""} · '
            f'<span class="add">+{pr["additions"]:,}</span> <span class="del">−{pr["deletions"]:,}</span> lines</div>'
            f'<ul class="prs">{"".join(pr_li(p) for p in shown)}</ul>{more}</article>')


def plugin_html(p):
    inst = f'<b>{p["installs"]:,}+</b> active installs' if p['installs'] else '<b>New</b> plugin'
    rating = (f'<span class="rating" aria-label="{p["rating"]} out of 5">★ {p["rating"]}</span> ({p["ratings"]})'
              if p['ratings'] else 'no reviews yet')
    return (f'<article class="plug"><h3><a href="https://wordpress.org/plugins/{esc(p["slug"])}/">{esc(p["name"])}</a></h3>'
            f'<p>{esc(p["description"])}</p><div class="row"><span>{inst}</span><span>{rating}</span></div></article>')


def repo_html(r):
    bits = [f'★ {r["stars"]}', r['language'], r['license'] if r['license'] not in ('', 'NOASSERTION') else '', f'updated {r["pushed"]}']
    meta = ' · '.join(esc(b) for b in bits if b)
    desc = f'<p class="desc">{esc(r["description"])}</p>' if r['description'] else ''
    return (f'<article class="proj"><header><h3><a href="https://github.com/{esc(r["name"])}">{esc(r["name"])}</a></h3>'
            f'<span class="meta">{meta}</span></header>{desc}</article>')


def render_page(s, projects, plugins, repos):
    external = [p for p in projects if not p['own']]
    top = sorted(external, key=lambda p: -p['stars'])[:6]
    top_html = ''.join(
        f'<a class="top" href="https://github.com/{esc(p["repo"])}"><strong>{esc(p["repo"])}</strong>'
        f'<small>★ {compact(p["stars"])} · {p["merged"]} merged</small></a>' for p in top)
    chips = ''.join(f'<li class="chip">{esc(k)}<b>{v}</b></li>' for k, v in s['themes'].items())
    title = f'{s["name"]} — open source work'
    desc = (f'{s["plugins"]} free WordPress.org plugins and {s["merged"]} merged pull requests '
            f'across {s["projects"]} open source projects.')
    bio = f'<p class="bio">{esc(s["bio"])}</p>' if s['bio'] else ''
    plugins_html = ''
    if plugins:
        plugins_html = (f'<h2>Free plugins on WordPress.org</h2><div class="plugins">{"".join(plugin_html(p) for p in plugins)}</div>'
                        f'<p class="note">Plugins where <a href="https://profiles.wordpress.org/{esc(s["wporg_user"])}/">@{esc(s["wporg_user"])}</a> '
                        f'is a listed contributor. WordPress.org reports active installs as a lower bound, shown with a plus sign.</p>')
    repos_html = ''
    if repos:
        repos_html = f'<h2>Open source repositories</h2>{"".join(repo_html(r) for r in repos)}'
    installs = f'{s["installs"]:,}+' if s['installs'] else '0'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title><meta name="description" content="{esc(desc)}">
<meta property="og:title" content="{esc(title)}"><meta property="og:description" content="{esc(desc)}">
<style>{CSS}</style></head><body><main class="wrap">
<section class="hero"><img src="{esc(s['avatar'])}&s=192" alt="" width="96" height="96">
<div><h1>{esc(s['name'])}</h1><p class="handle"><a href="https://github.com/{esc(s['user'])}">@{esc(s['user'])}</a> on GitHub</p>{bio}</div></section>
<section class="stats" aria-label="Summary">
<div class="stat"><b>{s['plugins']}</b><span>free WordPress.org plugins</span></div>
<div class="stat"><b>{installs}</b><span>combined active installs</span></div>
<div class="stat"><b>{s['merged']}</b><span>merged pull requests</span></div>
<div class="stat"><b>{s['external_projects']}</b><span>projects owned by others</span></div>
<div class="stat"><b>{s['lines']:,}</b><span>lines changed in those PRs</span></div></section>
<p class="note">Pull request counts are public merged pull requests only ({s['open']} more are open and not counted).</p>
{plugins_html}
{repos_html}
<h2>Contributions to other projects</h2>
<ul class="chips">{chips}</ul>
<p class="note">Grouped automatically by keywords in each pull request title.</p>
<h2>Largest projects I have contributed to</h2><div class="grid">{top_html}</div>
<h2>All projects</h2>{''.join(project_html(p) for p in projects)}
<footer>Built from public GitHub and WordPress.org data on {esc(s['generated'])}. Refreshed daily by a GitHub Action.
Source: <a href="https://github.com/{esc(s['user'])}/contributions">{esc(s['user'])}/contributions</a>.</footer>
</main></body></html>
"""


def render_badge(n):
    label, value = 'merged PRs', str(n)
    lw, vw = 74, 8 + 7 * len(value)
    w = lw + vw
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="20" role="img" aria-label="{label}: {value}">'
            f'<rect width="{lw}" height="20" fill="#555" rx="3"/><rect x="{lw}" width="{vw}" height="20" fill="#2457d6" rx="3"/>'
            f'<rect x="{lw - 3}" width="6" height="20" fill="#2457d6"/>'
            f'<g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,sans-serif" font-size="11">'
            f'<text x="{lw / 2}" y="14">{label}</text><text x="{lw + vw / 2}" y="14" font-weight="bold">{value}</text></g></svg>')


def render_markdown(s, projects, plugins):
    rows = [f"| [{p['repo']}](https://github.com/{p['repo']}) | {p['merged']} | ★ {compact(p['stars'])} |"
            for p in projects if not p['own']][:8]
    plug = ', '.join(f"[{p['name']}](https://wordpress.org/plugins/{p['slug']}/)" for p in plugins[:5])
    head = (f"**{s['plugins']} free WordPress.org plugins** ({s['installs']:,}+ combined active installs) and "
            f"**{s['merged']} merged pull requests** across **{s['external_projects']} projects owned by others**. "
            f"[See the full showcase →]({SITE_URL})\n\n")
    if plug:
        head += f"Most-installed plugins: {plug}.\n\n"
    return (head + "| Project | Merged PRs | Stars |\n|---|---:|---:|\n" + "\n".join(rows) +
            f"\n\n<sub>Updated {s['generated']} from public GitHub and WordPress.org data.</sub>\n")


if __name__ == '__main__':
    main()
