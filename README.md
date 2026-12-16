# Grocery compare

A skill for an always-on AI agent. The user sends a grocery list, and the agent builds the most affordable basket from live prices in Israeli supermarkets, delivery included.

**Status: the design is finished and tested on saved price files. The script (`scripts/collect.py`) is not built yet, so the skill cannot run yet.**

- `SKILL.md`: what the agent reads and follows.
- `NEW-PRODUCT.md`: how the agent searches for a product with no saved list.
- `products.json`: the saved product lists, with the matching products in each store.
- `BUILD-SPEC.md`: what the script must do, and the setup for each agent.
- `DUET-TEST.md`: what was tested on the agents' own computers, and what is still open.
- `tests/`: checked product lists for testing the search.
- `reference/`: a working example of signing in to the stores' public price site.

The tool never orders, pays or signs in to a user's account.
