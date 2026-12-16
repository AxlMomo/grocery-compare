# Grocery compare

A skill for an always-on AI agent. The user sends a grocery list, and the agent builds the most affordable basket from live prices in Israeli supermarkets, delivery included.

**Status (16 December 2026):** the script `scripts/collect.py` is built. Its offline tests pass (`python3 scripts/test_collect.py`). A live run from an empty folder on a computer in Israel downloaded all five stores in 16 to 45 seconds, and a 16- to 22-line basket took 3 to 5 seconds more. Carrefour also answered there. Not yet tried: a run on an agent's own cloud computer with the script from this repo, and the daily deal watch.

- `SKILL.md`: what the agent reads and follows.
- `NEW-PRODUCT.md`: how the agent searches for a product with no saved list.
- `scripts/collect.py`: downloads the official price files, then collects, records and adds up. Python 3.9 or newer, standard library only (the tests pass on Python 3.9.6 and 3.12, the lowest and newest versions tested).
- `stores.json`: store sources, delivery fees and the meaning tables the script reads.
- `products.json`: the saved product lists, with the matching products in each store.
- `BUILD-SPEC.md`: what the script must do, and the setup for each agent.
- `DUET-TEST.md`: what was tested on the agents' own computers, and what is still open.
- `tests/`: checked product lists for testing the search.
- `scripts/test_collect.py` and `scripts/fixtures/`: offline tests, with trimmed copies of the 15 December 2026 price files.
- `scripts/sweep.py`: after `update`, runs every saved list in every store in seven amounts and checks each cheapest way against the files (deal text, shelf price per unit, the other stores, the file's own unit price). Run it on any day's files; it lists every outlier for a person to read. On the 16 December files: 2,870 combinations, 66 findings, each explained (deep deals that match their text, house brands, one file size that looks wrong).
- `reference/`: a working example of signing in to the stores' public price site.

## Start from the repo link

Give the agent this repository's link and ask it to use the skill. The agent:

1. Downloads the repository: `git clone <link>`, or the ZIP from the repository page (Code, Download ZIP). It needs no other files.
2. Reads `SKILL.md` and follows it.
3. Runs `python3 scripts/collect.py update` from the repository folder. The script finds `products.json` and `stores.json` itself and keeps its downloads in a temporary folder.

If the agent's computer limits network access, allow these hosts: `prices.shufersal.co.il`, `pricesprodpublic.blob.core.windows.net`, `url.publishedprices.co.il`, and `github.com` (with `codeload.github.com` for the ZIP) to download the repository. When a store host is missing, `update` stops with exit code 4 and names it.

The tool never orders, pays or signs in to a user's account. The only sign-ins are the price site's public user names, which have no password.
