# Build spec: `scripts/collect.py`

The collector for the grocery-compare skill. It downloads the official price and deal files, keeps every fact, answers lookups, keeps the saved product lists (`products.json`) and the working list, and adds up. It never ranks, filters, shortens or judges: the agent does that (see `SKILL.md`, "Who does what").

Two paths:
- **Normal basket.** Every line maps to a saved list. One `basket` command returns today's price, price per unit and deals for every saved code of those lists in every store, the cheapest ways to reach each amount, and upkeep, and starts the working list. No search and no helper.
- **New product.** A line with no saved list gets the full search with a second searcher and the working list (`NEW-PRODUCT.md`), once; `products save` then stores the result as a list.

Why: in the full-basket trials each basket searched every product from scratch, in five stores, twice. A 12-line basket took 14 to 21 minutes, and two agents reached different answers.

Evidence: files downloaded on 15 December 2026 by the build audit. "Seen" below means seen in those files.

## Design: where the script runs

The agent runs the script on its own computer. The tests on 16 December 2026 chose this (results below): Duet ran Python 3 and downloaded real Shufersal files.

**Requirements, for any agent:**
- Python 3.9 or newer, standard library only (corrected 16 December: the tests pass on 3.9.6 and 3.12; 3.12 was the first target). Paths are relative to the script: `products.json` and `stores.json` sit in the skill folder, one level above `scripts/` (corrected 16 December: the repo keeps them at its root).
- Works from an empty disk on every run: downloads, cache and the working list go to a temporary folder. It is one fixed folder, `grocery-compare-<user>` in the system's temporary directory, so the separate commands of a session share it; `--data DIR` picks another. Lookups refuse a folder whose last `update` ran on an earlier day. No rule may depend on an earlier run. The count-drop check compares with expected counts shipped in `stores.json`, not with the last run.
- The saved lists may not persist. `products save` writes this run's copy; the agent also keeps new finds in its memory and shows them to the user, who adds them to the next version of the skill.
- A blocked host is told apart from a store's own refusal. A proxy refusal ("ProxyError: Tunnel connection failed: 403 Forbidden") gives one error that names the host and lists the three hosts to allow: `prices.shufersal.co.il`, `pricesprodpublic.blob.core.windows.net` (Shufersal's .gz files) and `url.publishedprices.co.il`. A store's own error (an HTTP status from the store) stays a FAILED store with its reason. The other stores are still collected; the blocked store shows status BLOCKED, and `update` exits 4 at the end with the message (corrected 16 December: "stops the run" would have thrown away the stores that answered). A host that does not resolve is a FAILED store whose reason names the host to allow.
- Nothing in the script or in `SKILL.md` and `NEW-PRODUCT.md` names an agent product. Product-specific setup lives only in the sections below.
- Preferences and purchases live in the agent's own long-term memory, never in a file on its computer.

**How the skill reaches the agent:** GitHub holds the master copy of the skill folder (`SKILL.md`, `NEW-PRODUCT.md`, `BUILD-SPEC.md`, `products.json`, `stores.json`, `scripts/collect.py`). The user downloads it as a ZIP and uploads it in the agent's settings, or gives the agent the repo link and the agent downloads the repo itself (`README.md`, "Start from the repo link"). A new version is a new upload or a new download. Deliver the script only as a file: code pasted into a chat can have its URLs turned into Markdown links, which breaks it.

### Duet

- Setup: the skill ZIP uploaded in Claude's settings; the three hosts added to the network allowlist the user controls.
- Tested by the user on 16 December 2026, on Duet's computer: Python 3.13.18 on Linux x86_64 runs; third-party packages unknown. Duet states that its computer is wiped after a period without activity. With the three hosts allowed, code reached them and parsed real downloads: Shufersal 011 with 5,631 items, Tiv Taam 073 with 4,715, AM:PM 578 with 4,795. A host not on the allowlist fails with "ProxyError: Tunnel connection failed: 403 Forbidden". `raw.githubusercontent.com` also answers.
- Not yet tried: Rami Levy's sign-in, Shufersal Online 413, the deal files and change files, a script bundled in an uploaded skill, memory, and a silent scheduled task (`DUET-TEST.md`).

### Fallback: GitHub job

If an agent cannot reach the stores, a scheduled GitHub Actions job runs `collect.py update --out DIR` each morning and hourly until evening (Israel time) in a private repository and commits the data; the agent runs lookups with `--data DIR`. The price age is then at least the time since the last job, and the "as of" time shows it.

## Sources and store ids

| Store | Kind | Source | Chain id | Sub-chain | Store id |
|---|---|---|---|---|---|
| Shufersal | branch | `https://prices.shufersal.co.il/FileObject/UpdateCategory?catID=<type>&storeId=11` | 7290027600007 | 001 | 11 |
| Shufersal Online | online | same site, `storeId=413` | 7290027600007 | 002 | 413 |
| Tiv Taam | branch | `https://url.publishedprices.co.il`, public user `TivTaam`, empty password | 7290873255550 | 000 | 073 |
| AM:PM | branch | same portal, public user `doralon` | 7290492000005 | 001 | 578 |
| Rami Levy Online | online | same portal, public user `RamiLevi` | 7290058140886 | 001 | 039 |
| Carrefour (optional) | online | `https://prices.carrefour.co.il/` | 7290055700007 | 001 | 471 |

- Shufersal `catID`: 1 price changes, 2 full prices, 3 deal changes, 4 full deals, 5 store list.
- The portal's public user names are published for everyone and have no password. They are not the user's accounts; the skill's "never signs in" rule is about the user's own accounts.
- `stores.json` holds this table, and per store: delivery fee, minimum order, the date each was checked, the reward-meaning table (rule 7), and the known discount types and clubs with their meaning. The script reads these from `stores.json`, never from code. Researched delivery fees: ₪35.90 each for Shufersal Online, Rami Levy Online and Carrefour, checked in November and December 2026. Carrefour's minimum order is unverified.

## Commands

Every command prints JSON to standard output and one count line to standard error, except `basket`, which prints a flat table by default (`--json` for JSON). Every list carries its `count`.

| Command | Returns |
|---|---|
| `update [--store ID ...] [--out DIR]` | Downloads and applies files; prints the status of every store (see "Failure behaviour") |
| `status` | The last update's status per store, without downloading |
| `products` | One line per saved list: id, name, what fits, how well it was checked, number of codes |
| `basket NAME LINE=LIST:AMOUNT ... [--clubs CHAIN:ID ...] [--coupons] [--skip ID ...] [--store ID ...] [--json]` | See "Saved product lists". Starts the working list `NAME`. The value after `CHAIN:` is a club id, or words that a club-by-text deal names (`shufersal:תו זהב`) |
| `products save LIST --line LINE [--name TEXT --fits TEXT] [--drop-gone]` | See "Saved product lists" |
| `search WORD [WORD ...] [--all] [--not WORD ...] [--store ID ...] [--line LINE --by me\|helper]` | Every product whose name or description contains any of the words, also inside a longer word (`--all`: every word; `--not`: none of these). Each result carries its deals (rule 18). With `--line`, the results are also written to the working list. No limit, no ranking |
| `barcode CODE [CODE ...] [--store ID ...]` | Every product with those barcodes |
| `weighed --store ID` | Every product sold by weight in that store |
| `deals --id DEAL_ID ... --store ID ...` | The deal whole (all groups, all item rows). Several `--store` values are allowed. `deals --barcode` was dropped (see "Can be dropped") |
| `clubs` | Every club id and club name in today's deal files, per store |
| `--allow-old` (with any lookup) | Not built (it can wait): a lookup on a folder from an earlier day stops and asks for `update` |

An unknown store id, filter or option stops with an error and exit code 2. `--help` works on every command (`collect.py basket --help`). A filter never returns an empty success. `--help` states the matching rule (any word, inside longer words) and shows `--all` and `--not`. Lookups cover every store in `stores.json` except optional ones (Carrefour), which join only when named with `--store`. Store ids also accept the store number and the short name used in `basket` output (SH, SO, TT, AM, RL, CF). Carrefour joins the default lookups once `update --store carrefour` ran that day. A search that matches nothing is a count of 0 with exit 0; "never an empty success" means a wrong store id, filter or option is an error, never an empty list.

## Saved product lists

`products.json` ships with the skill. One list per common product ("cottage", "toothpaste"):

| Field | Meaning |
|---|---|
| `name`, `fits` | The product as a user writes it, and what belongs on the list |
| `checked`, `source`, `made` | How well the list was checked (hand-checked, or less checked), where it came from, and the date |
| `words`, `with`, `not` | Search words for upkeep: a product matches when its name or description contains any word, also inside a longer word; with `with`, it also needs one of those; with `not`, none of those |
| `items` | One entry per code: name, size, the stores where it fits, `doubt` (a caveat in words), `tags` (short caveats defined under the file's `tags`) and `unsure` (true, or the stores where, when it may not fit at all) |
| `unsure_tags` | The tags that make an item unsure in this list: shown, never counted, unless the user asked for it or their memory allows it. Meat, poultry and fish lists: `frozen`, `thawed`, `bone`; the chicken breast list adds `breaded`, `coat` (names do not say whether it is breaded) and `meat` (names do not say which meat). `sliced` (raw sliced breast, schnitzel) counts. Changing a decision is a one-line change here |
| `common_size` | The size most of the list's fitting products come in: an item count ("25 items") when most names state one, otherwise the commonest size, or "by weight". Set from the saved products (rule 28) |
| `other_matches` | Codes that matched the words on the `made` date and do not fit |

File-wide: `tags` (each tag's letter and meaning: F frozen, T thawed, B bone, S sliced, R breaded, C breading unclear, N meat unclear, K kebab or hamburger mix, which may hold lamb or added fat, Z check size: rule 31) and `unit_weights_g` (one weight estimate per loose product, so a count such as "6 cucumbers" becomes the same weight in every run: cucumber 150 g, red pepper 200 g, tomato 150 g, onion 150 g, potato 200 g, sweet potato 300 g, carrot 100 g, lemon 120 g, orange 200 g, avocado 200 g, banana 150 g, apple 180 g, garlic 50 g, ginger 100 g).

Tags are set when the lists are built: frozen or thawed when the product's name in any store says so; bone for whole, halved or `ע.ע` breast with no word saying boneless; sliced for schnitzel or sliced breast, with breaded when a name or description in any store says breaded, coated or seasoned, coat when none says fresh, sliced or unbreaded, and meat when none names chicken; mix for ground meat labelled for kebab or hamburger. In the tuna list, a tuna whose type is not stated is unsure.

`basket NAME LINE=LIST:AMOUNT ...` (a bare `LIST` uses the list id as the line id; no amount means 1 kg of loose produce or one pack):
- **Amounts:** `N` (a count: packs, or for loose produce N × the weight in `unit_weights_g`), `Nkg`, `Ng`, `Nl`, `Nml`, `Nu` (items such as bags, rolls or cans, read from the name: "25 שקיקים", "4*160", "32 גלילים") or `large`: the largest pack any store sells among the line's fitting products, the same amount in every store, in items when any pack states its count (a pack whose name gives no count is one item, rule 27; a `check_size` pack never sets it alone, rule 31), otherwise in kilos or litres. The amount is printed in the line header.
- **Table:** one row per code: code, name, size, then per store a cell (shelf price, price per kilo, litre or unit, deal refs, `U` when unsure), then tags and a doubt ref. A price per unit that is zero or more than ten times away from the line's median for that unit is printed "unknown", and the size "unknown (file: ...)" when no store's value is possible (Rami Levy's Royal 32 rolls at 17 m; AM:PM toilet paper at ₪0.00 a metre).
- **Ways:** per line and store, up to three cheapest ways to reach the amount from counted products (not unsure), with the calculation: shelf packs, deals as buyable sets, and a mix of several products when it is cheaper than any single one. A deal's maximum quantity limits the whole deal, not each product: in a mix, a limited deal keeps the sets of one product only. Two-group deals (a condition group, then a reward group) and Rami Levy type 9 are computed when their text agrees with their fields (rule 7). Per-kilo deals for products sold by weight count only when the amount reaches their minimum. Every usable deal not computed (unclear meaning, below its minimum, above the shelf price, text and fields disagreeing, ended or not started) is listed under the ways with its text and reason; the agent reads it.
- **Deals:** usable deals once per store, as refs (`SH7`); identical deals share one ref and list their ids. A deal covering more than 1,500 products is one store note with its product count and how many of the basket's rows it covers. Club deals (club field set, or text naming a club, card or tier: מועדון, תו זהב, פלטינה, כרטיס) for clubs not given with `--clubs` (chain and id, rule 26), and coupon deals without `--coupons`, are listed once per store with how many rows each covers. No code lists inside deals; `deals --id` gives the full rows. One legend for the tags.
- Upkeep per line: `NEW`, every product in a store whose name or description matches the list's words and whose code is in neither `items` nor `other_matches`; `GONE`, every listed code missing from a store where it is listed. A new product whose name shares no word with the list's products (beyond its search words, units and store names) is printed as `UNLIKELY NEW`, counted on its own, and marked unlikely, so it does not block `list check` (added 16 December: an 8-line basket had 40 new rows, socks and lentils among them).
- Store status, "as of" time and delivery fee per store.
- It starts the working list `NAME`: each listed product accepted, or unsure when the list says so (unsure by `unsure_tags` is also marked shown); each new product open, so `list check` fails until the agent marks it.
- `--json` gives the same content with each cell's full deal ids, for tests.
- Measured on the trial's 12-line basket: 400 products, 127 deals, about 81 KB (125 KB before this format), about 2.5 seconds offline.

`products save LIST --line LINE` writes the line's outcomes into the list: accepted and unsure products join `items` (with the outcome's reason as the doubt), rejected matches join `other_matches`, and the words of the line's `--by me` searches join `words`. A new list needs `--name` and `--fits`; its `checked` says whether a second searcher took part. `--drop-gone` removes listed codes missing from today's files. When the file cannot be written, the command prints the entry and exits 3: the agent keeps it in memory and tells the user.

The first lists (15 December 2026): 74 from `tests/` (confirmed products, with unclear ones kept as unsure) and 8 from the earlier blind test (cucumber, tomato, olive oil, toilet paper, basmati rice, potatoes, tuna in oil, large eggs), the union of two searchers reviewed once, marked less checked. `tests/` stays separate, for testing the search.

### Working list

The working list records and checks; it never decides. One list per basket, kept as a file next to the cache (`work/<basket>.json`), in the run's temporary folder, so the helper and the agent write to the same list. List commands act on the last list started; `--basket NAME` picks another.

| Command | Does |
|---|---|
| `list start BASKET LINE_ID=TEXT ...` | Starts a list with its basket lines. Lines are ids such as `cottage=cottage 5%`. `basket` also starts one |
| `list add LINE_ID=TEXT ...` | Adds lines to the current list, for a product with no saved list |
| `search ... --line LINE --by me\|helper` | Writes the results, with their deals and `same_barcode` rows, under the line, joined by store and code, with who found each |
| `list show LINE [--open] [--store ID]` | Shows the line's products and their outcomes. The helper's rows stay hidden until a `--by me` search exists for that line |
| `list mark LINE accept\|reject\|unsure (CODE[@STORE] ... \| --match WORD \| --rest) [--reason TEXT] [--show]` | Records an outcome for many products at once. `--match`: every product of the line whose name or description contains the word; `--rest`: every product still without an outcome. `reject` needs `--reason`. `--show` marks an unsure product to be shown to the user |
| `list choose LINE STORE (CODE --qty N [--deal DEAL_ID --cost X] \| --missing [--offer CODE])` | Records the store's product for the line. Without a deal the cost is shelf price × quantity; with a deal the agent gives the counted cost, and the deal must be attached to that product. `--missing` records the line as missing; `--offer` names a different product that is shown and never counted. `list choose --file FILE` records many choices, one JSON object per line |
| `list check` | Exit 0 only when every product has an outcome, every accepted or unsure product has its deals attached, every line has a choice or `--missing` in every store with prices, no choice is unsure by its list's `unsure_tags`, and every unsure product cheaper per unit than the store's choice as counted (deal included) is marked `--show`. Otherwise lists each failure and exits 1 |
| `list total` | Per store: the sum of the recorded choices plus delivery from `stores.json`, the missing lines, and each store's "as of" time. Also `common_items`: per store, the sum over only the lines no store is missing, with the lines left out, for a fair comparison when a store misses something. And `without_delivery`: the cheapest choice per line among the stores with no delivery fee (a tie goes to a store already in the walk), its total, the lines no local store has, each local store alone, and a ready line "Walking: X and Y, ₪Z; one store: ...". Refuses while `list check` fails |

Matching: ignore case, and treat the Hebrew quote marks (`"`, `״`, `'`, `׳`) and repeated spaces as equal. No stemming: the agent supplies the variants.

## Output fields

**Product:** store, barcode, name, description (the full-name field, rule 5), shelf price, sold by weight (yes/no), quantity, unit, units in package, the file's own unit price as given, computed price per kilo / litre / unit, `unit_flags` (see rule 12), source file and its time, `deals` (rule 18), and `same_barcode`: for a shared barcode (rule 15), the row of that barcode in every other store (store, name, description, shelf price), whether or not it matched the search words.

**Deal** (rule 13), nested deal > groups > item rows:
- Deal: id, text, remarks, start and end date, start and end hour, days, club id and club name, coupon (yes/no, with the reason: field or text), redemption limit, multiple-discounts flag, IsGiftItem, source file and time.
- Group: minimum spend, discount type.
- Item row: barcode, reward type, `reward_meaning` (rule 7), minimum and maximum quantity, discount rate, discounted price, discounted unit price, sold by weight flag, shelf price of that product in the same store (empty when the product has no price row).

**Store status:** see "Failure behaviour".

## Rules

1. **Change files.** A store's day starts with a full file and adds change files during the day. Apply every change file newer than the newest full file, in timestamp order; a row in a change file replaces the product's row, and a new barcode is added. The store's "as of" time is the newest file applied. Seen: AM:PM cucumber went from ₪13.90 to ₪15.90 at 10:09; Rami Levy had 439 changed products in ten change files. Same for deal files. A change file can hold the store's whole list (AM:PM's 09:00 change file did); apply it the same way. A change file that is listed but cannot be downloaded sets PARTIAL: Carrefour lacked 4 listed change files.
2. **Shufersal's list.** Shufersal lists only the newest file of each type, and its download links expire after about 25 minutes. Download right after listing, and list again when a link fails. Keep the names of change files already applied. When the listed change file is newer than the full file and no earlier change file of the day was applied by an earlier `update` in the same folder, set PARTIAL with reason "change files may be missing", unless the cumulative test (see "Unproven") has passed (`shufersal_cumulative_proven` in `stores.json`). From an empty folder this is every run after the store's first change file of the day.
3. **Every deal.** Return every deal: coupon deals, club deals, and deals covering any number of products (one Shufersal deal covers 14,893). A deal is a coupon when its coupon field is 1 or its text contains `קופון` or `קופ.`. Print counts per store: deals, coupon, club, multi-group, and deals with more than 1,500 products.
4. **Groups stay.** Keep deal > groups > item rows. A deal with a condition group and a reward group (for example "buy from this list, get that item") must stay two groups, so that a 1+1 or a second-at-50% is never read as the shelf price.
5. **Short names.** Names are cut at 20 characters (AM:PM) or 24 (Shufersal). Search the description field as well as the name. That field is `ManufactureItemDescription` in four stores and `ManufacturerItemDescription` at Rami Levy (tags in any case); read both spellings into one field. Reading one spelling once skipped four stores in silence.
6. **Cache.** Within a run only: the disk may be empty at the next run. A cached parse belongs to its source files (name, size, timestamp). It is used only while those are still the newest files for the store; any newer file rebuilds it. Prices from an earlier day are never served without `--allow-old`.
7. **Reward type differs by chain.** Keep the raw reward type, and add `reward_meaning` from a per-chain table in `stores.json`. A pair not in the table gets `unknown` and is counted (rule 14). Seen on 15 Dec:
   - Shufersal, Tiv Taam, AM:PM: type 1 and type 10 are "this many for a total of this price"; type 2 is percent off; type 3 is a fixed unit price.
   - Rami Levy: type 1 is the price for the minimum quantity (minimum 1 makes it a fixed unit price; "2 for ₪45" has price 45 and unit price 22.50); type 2 percent deals carry price 0 and the rate only.
   - The discounted unit price is per product at Rami Levy and per unit of measure elsewhere (Tiv Taam wine "2 for ₪95": unit price 6.29).
   - Corrected 16 December. Shufersal, Tiv Taam, AM:PM: type 0 is a condition row: the products to buy at the shelf price, in the first group of a two-group deal (also the rows of some coupons). In a two-group deal the second group's row is the reward, whatever its type (1 or 10): a discount rate on its minimum quantity, 100 meaning free ("1+1", "2+1"), 50 meaning half ("the second at 50%"). Type 12 rows appear only in store-wide club and coupon deals (hundreds of rows) and are not computed.
   - Rami Levy: type 9 is "A+B gift": the minimum quantity is A+B, and B of them are free ("2+1 מתנה" has minimum 3).
   `basket`'s ways compute a deal only when its meaning is known and, for a two-group deal or type 9, its text agrees with its fields (A+B, or "the second at X%"). Every usable deal the ways leave out is named under the line's ways with its text and the reason; the agent reads it.
8. **Text and fields can disagree.** Return both untouched. Seen: Shufersal ground beef, text "2 for ₪120", fields 1.5 kg for ₪90.
9. **Shelf price beside the deal.** Every item row carries the shelf price. Seen: the same beef deal (₪60 a kilo) covers Shufersal Online's fresh ground beef, whose shelf price is ₪59.90 a kilo.
10. **Header check.** Read each file's header chain, sub-chain and store id, and compare with the file name and `stores.json`. A mismatch sets PARTIAL with both values. Seen: Carrefour store 471's price files say store 530 inside. Carrefour answered a Mac in Israel and will probably refuse a computer outside Israel.
11. **File names.** A name with four parts after the chain id is sub-chain, branch, date, time: `PriceFull7290058140886-001-732-20261215-...` is branch 732 of sub-chain 001, never branch 001. Rami Levy's two-part names are branch and timestamp. Match the branch against `store_id`, never the sub-chain. Match file types ignoring case (`PriceFull` and `pricefull`), and pick the newest by the timestamp in the name, never by list order. Timestamps seen: `20261215-004004` (most chains), `202612150521` (Rami Levy), and a cut `20261215-020` (Shufersal's store list).
12. **Units.** Compute price per kilo, litre or unit from price, quantity and unit, and flag what cannot be trusted in `unit_flags`: `zero_quantity`, `unit_unknown`, `file_unit_price_differs` (Rami Levy's file unit price is price ÷ 100, and its units-in-package is the carton). The script does not guess tray weights; the agent marks them ≈ (a packed meat tray, a whole fillet). A whole or halved chicken breast may have a bone and is not a heavier boneless breast: the saved list tags it `bone`, which is unsure, and it stays out of a plain chicken breast choice.
13. **Deal fields.** The full list is under "Output fields". A field missing in a chain's format is returned empty, never dropped.
14. **Unknown values.** A reward type, discount type, unit or club value not in `stores.json` passes through raw and is counted per store in the status. An unknown value alone never makes a store PARTIAL.
15. **Same barcode in other stores.** Every product result carries `same_barcode`, so cross-store matching never depends on the agent asking. In the tests this caught most of what both searches missed: AM:PM salmon named only "8457", Hellmann's light mayonnaise named a reduced-calorie spread, a Greek yogurt with no word for yogurt; it also exposed Tiv Taam 7290110114794, listed as plain water and peach-flavoured elsewhere. Only shared barcodes are joined: 8, 12, 13 or 14 digits with a valid check digit, outside the in-store ranges (as a 13-digit code: starting 02, 04 or 20 to 29). An 11-digit code is joined with its 12 or 13-digit form when only leading zeros are missing. Codes from 7290000000000 to 7290000001999 are never joined across chains: chains use them for different loose products (red pepper in one, a delivery fee in another; eggplant and mushrooms; squash and radish). Short store-only codes, such as Rami Levy's `101` (cucumber) and AM:PM's `40363` (cucumber), are never joined.
16. **No cross-store removal.** A barcode is never left out of one store's results because another store already returned it. Every store's rows are returned in full.
17. **Empty fields.** When a field the store's format should carry (name, description, price, quantity, unit) is empty in every row of a store, that store is PARTIAL with reason "field empty for the whole store", named.
18. **Deals with every result.** Every product result carries every deal that covers it, so the agent never has to ask per barcode: the deal's fields, all its groups with their item counts, and the item rows for that product (a deal can cover 14,893 products; `deals --id` returns it whole). In the full-basket trials four winners came from deals on products the agent had not asked about.
19. **By-weight deals.** For a product sold by weight, a deal's minimum and maximum quantity are in kilos; the output says so.
20. **Club by text.** A deal whose text or remarks name a club, card or tier (מועדון, תו זהב, פלטינה, כרטיס, אשראי) is a club deal whatever its club field says, with `club_by_text` set. Seen: Shufersal "תו זהב 5%" deals with an empty club field.
21. **Impossible sizes.** A size or price per unit that cannot be true is shown as unknown, never used to compare (rule in "Saved product lists", Table).
22. **Ways, not choices.** `basket` computes the cheapest ways to reach an amount, and `list total` the cheapest local split, from prices and recorded choices. Both are arithmetic; the agent still chooses. Seen in the trials: agents missed a cheaper way to an amount through a multi-pack deal on smaller packs, and advised a walk that was not the cheapest split.
23. **Portal sign-in.** `url.publishedprices.co.il` needs the token from the `csrftoken` meta tag of `/login`, posted to `/login/user` with the user name, an empty password and the token, with cookies kept. Without the token the portal answers 200 and stays on `/login/user`, which is how a first sign-in attempt failed. Success lands on `/file`; the file list request (`/file/json/dir`) needs the token from that page. A response still on a `/login` address is reported as "not signed in" (store FAILED with that reason), never as "no files".
24. **File format from the bytes.** Detect the compression from the first bytes, never from the name: Rami Levy Online's full price file is named `pricefull7290058140886-039-<YYYYMMDDHHMM>.gz` (lowercase, no sub-chain part), yet its content is a ZIP archive (starts with `PK`); a gzip file starts with bytes 1F 8B; anything else is read as plain XML. Older days stay listed, so pick the newest by the date in the name (rule 11). The reference code also removes null bytes from the XML before parsing.

25. **Skipped stores.** `basket --skip ID` leaves a store out; a FAILED store is left out the same way. Neither enters the working list: `list check` asks nothing for it, and `list total` leaves it out of the totals, `common_items` and the walking line, naming it once.
26. **Clubs by chain.** A club id is given with its chain (`--clubs shufersal:1`); an id without a chain is an error. A club deal counts as usable only in that chain's stores.
27. **Counts.** With `N`, a multipack is shown with its item count. Besides digits ("25 שקיקים", "4*160", "25*1.5", "2*10", "12 ביצי"), the words for a pair, three, four, six, eight and ten (זוג, שלישייה, רביעייה, שישייה, שמינייה, עשירייה) count. When no name gives the count, the same barcode's name in another store does (never the stores' own short codes, 72900000000…). With `Nu` or `large`, in a list normally sold in multiples (a common size of more than one item), a product whose count is still unknown is listed as "count unknown" beside the ways and never counted as one item (corrected 16 December: the earlier "is one item" read a ₪14.54 pack of 12 eggs as one egg); in other lists such a pack is one item.
28. **Common size.** For a count with no size (`N`), `ways` ranks packs of the list's `common_size` (the size its ordinary product is sold in) and shows other sizes apart, each with its difference in price per unit. When a pack of another size is cheaper per kilo or litre (or, with no size, for the same packs), it is also placed on the ways line right after the first common-size way, with both sizes. Seen: vinegar's common size was 500 ml (rice and balsamic), so rice vinegar at ₪15.90 led over plain vinegar at ₪6.90 a litre; it is now 1 l, and mineral water's 1.5 l.
29. **Check from the start.** `list check` runs every test from its first call. A choice that is unsure fails unless the agent accepted it with `list mark` (also one unsure by its list's tags, when the user asked for it). An unsure product is compared with the choice by the cost of the amount chosen, not by price per unit: in items for an `Nu` or `large` line counted in items, by weight or volume for a kilo or litre line, and in packs for a count `N`.
30. **Quantity units.** `--qty` is kilos for a product sold by weight and packs otherwise. `list choose` echoes the unit and refuses a fractional pack count.
31. **Check size.** A pack whose price per item is far out of line with the same kind of product in every store gets the tag `check_size` (Z), and does not set a `large` amount on its own. Seen: Rami Levy's Lipton green tea "100 bags" at ₪12.70, which may be 25 bags. The measure (set 16 December): a price per item below a third or above three times the line's median over every store, when at least five packs state a count; the tag saved in `products.json` also counts.

Reference: `reference/portal-login-example.py` (standard library) signed in and parsed 4,715 items for Tiv Taam 073, 4,795 for AM:PM 578 and 15,592 for Rami Levy Online 039 on 16 December. It is a reference, not the final script.

## First real version: what it needs

The trial tool grew past 1,300 lines while every basket searched from scratch. With saved lists, a normal basket and one new-product search need less. The trial tool stays as it is until the repeat test.

**Needed now**
- `update` and `status`: download, change files (rule 1), Shufersal's list (rule 2), header and branch checks (rules 10, 11), units (rule 12), store status and failure behaviour.
- `basket`, with deals per code (rules 7, 8, 9, 13, 18, 19) and upkeep (new and gone).
- `basket` with amounts, ways, the flat table and the compact deals (rules 20 to 22).
- The working list, in a temporary folder: `list start`, `add`, `show`, `mark`, `choose` (with `--file`), `check`, `total` (with `common_items` and `without_delivery`).
- The blocked-host error, the portal sign-in and the format check (rules 23, 24), and expected product counts in `stores.json`.
- Rules 25 to 31: skipped stores, clubs by chain, counts, common size, checks from the start, quantity units, check size.
- `products` and `products save`, with exit 3 on a read-only file.
- `search` with `--all`, `--not`, `--line --by`, same-barcode rows (rules 15, 16) and deals in results: the new-product path.
- `clubs`, for the first run.
- Tests 1 to 3, 5 to 12, 14, 15, 17, 19 to 22, 24 to 63.

**Can wait**
- `weighed`: a saved list already holds the loose products; the new-product path can use `search` until a by-weight line needs it.
- `--allow-old`: the disk may be empty at each run anyway.
- The count-drop limit (test 18), unknown-value counting beyond the count (test 16), and the empty-field check (test 23).
- Carrefour (test 13 beyond the header check).

**Built on 16 December:** everything under "Needed now", and from "Can wait" also `weighed` (NEW-PRODUCT.md names it), the count-drop limit, the empty-field check and Carrefour's download (it answered a computer in Israel and is PARTIAL on its header). Still waiting: `--allow-old`. Dropped: `deals --barcode`. Every test in the table has a test in `scripts/test_collect.py`; test 19 and test 40 run adapted (see the table).

**Second review, 16 December:** per-kilo deals use the deal's own price per kilo and are checked against the text; counts are used only when they agree with the file (else "count unknown"); `large` follows each list's `large` field (items, kg or l); short forms of frozen and thawed tag products; whole pieces above the amount are listed beside the ways; the same total amount in bigger packs is shown when cheaper; `list choose --add` records a mix; `products WORD` matches singular, plural and English; `basket` prints a short form by default (every omission with its count and command), the table with `--full`; `update` exits 0 for STALE and PARTIAL. Packs by weight or volume are counted in grams in the ways (10 g steps had counted 125 g as 120 g). `scripts/sweep.py` repeats the review's check on any day's files.

**Can be dropped**
- `deals --barcode`: `basket` and `search` attach every deal; `deals --id` stays for reading a whole deal.
- Test 4 stays; only its separate fixture can merge into the update tests.

## Failure behaviour

Per store, after `update`:

| Status | When |
|---|---|
| OK | Today's full price and deal files applied, with every change file, header matches |
| STALE | The newest full file is from an earlier day, or prices come from an earlier day with `--allow-old` |
| PARTIAL | Prices exist, but a change file or the deal file failed, change files may be missing (rule 2), the header mismatches, the product count is more than 10% below the expected count shipped in `stores.json`, or a field is empty for the whole store (rule 17) |
| FAILED | No usable price file after one retry. A downloaded file is recorded only when it decompresses to its end and parses; a broken one is downloaded once more, and the reason says what was wrong |
| BLOCKED | This computer's network allowlist refused the host (a proxy refusal); `update` exits 4 and names the hosts to allow |

A host blocked by the computer's network allowlist gives exit 4 and one message naming the host and every host to allow; it is not reported as a store failure, and the other stores are still collected. Two updates in the same data folder never run at once: the second waits, then finds the files already there.

A lookup names the stores it could not search ("NOT SEARCHED"), so "not found" is never "not searched". With no store at all, `basket`, the lookups, `list check` and `list total` exit 1.

Each store's status line: status, reasons, "as of" time, full and change files applied, product count, expected count, deal counts (rule 3), unknown-value count. The exit code is 0 when every store has prices (OK, STALE or PARTIAL, each with its status printed), and 1 when a store FAILED (2 for a wrong command; corrected 16 December: exit 1 for PARTIAL read as a failure).

## Tests

Each test uses a saved copy of the 15 Dec files, with the expected answer written next to it. Built 16 December as `scripts/test_collect.py`: a local server plays the three store sites from trimmed copies in `scripts/fixtures/2026-12-15/` (every code in `products.json` and `tests/`, the deals that cover them, Shufersal Online's 14,893-product deal whole, Rami Levy's change files whole), so the download code runs offline. Test hooks, for tests only: the environment variables `GROCERY_COMPARE_URL_MAP`, `GROCERY_COMPARE_TODAY`, `GROCERY_COMPARE_STORES`, `GROCERY_COMPARE_PRODUCTS`, `GROCERY_COMPARE_WORK` and `GROCERY_COMPARE_RETRY_WAIT`.

| # | Case | Passes when |
|---|---|---|
| 1 | AM:PM cucumber, full file plus change files | Price ₪15.90, "as of" at least 10:09 |
| 2 | Rami Levy change files | 439 changed products applied |
| 3 | Shufersal list with one change file newer than the full file, none seen before | Store is PARTIAL, reason "change files may be missing" |
| 4 | Shufersal link expired | Lists again and downloads; no FAILED |
| 5 | Coupon deals | Every deal with coupon field 1, `קופון` or `קופ.` in its text is returned with coupon yes; counts printed |
| 6 | Big deal | Shufersal Online's 14,893-product deal is returned whole |
| 7 | Two-group deal (Shufersal coupon "₪50 over a list", condition group plus reward group) | Two groups returned, each with its rows |
| 8 | Short name | In the four stores with a separate description, a search for a word only in the description finds the product; at Rami Levy, where the description equals the name, the `ManufacturerItemDescription` spelling is read and not empty |
| 9 | Cache | A newer source file makes the next lookup use the new prices |
| 10 | Reward meaning | Rami Levy "2 for ₪45" has price 45, unit price 22.50, meaning from the Rami Levy table; a Rami Levy percent deal has price 0 and its rate |
| 11 | Text against fields | Shufersal beef deal returns text "2 for ₪120" and fields 1.5 kg, ₪90 |
| 12 | Deal above shelf | That deal's row for Shufersal Online fresh ground beef carries shelf price ₪59.90 |
| 13 | Header mismatch | Carrefour 471 file with store 530 inside: PARTIAL, both ids shown |
| 14 | File names | Lowercase `pricefull` found; newest picked by timestamp when the list order is different |
| 15 | Units | A Rami Levy 500 g pack gives ₪ per kilo = price × 2, with `file_unit_price_differs`; a zero quantity gives `zero_quantity` |
| 16 | Unknown values | A made-up reward type passes through and is counted; status unchanged |
| 17 | Failure | One store's download refused: that store FAILED, others unchanged, exit code 1 |
| 18 | Count drop | Product count 20% below the expected count in `stores.json`: PARTIAL with both counts |
| 19 | Search completeness | Run with the words of the blind searches, every confirmed product in `tests/` is returned; none lost. The blind searches' words are not in the repo, so the test runs each saved list's words: on 16 December they found 4,612 of the 4,657 confirmed products in the files (the test asks for 98%). The basket reads saved codes, so this touches only upkeep |
| 20 | Same barcode | A search for salmon at AM:PM returns, through `same_barcode`, the product named only "8457"; Tiv Taam 7290110114794 carries its peach-flavoured names from other stores |
| 21 | Shared barcodes only | 72900000000xx loose-produce codes are not joined across chains (red pepper and a delivery fee); a code starting 20 to 29 is not joined; an 11-digit code joins its 13-digit form with leading zeros |
| 22 | No cross-store removal | A barcode sold in all five stores is returned once per store |
| 23 | Empty field | A store file with the description field removed: PARTIAL, reason names the field |
| 24 | Filters | `deals` with two `--store` values returns both stores' deals; an unknown store id stops with exit code 2 |
| 25 | Search words | `--all` needs every word; `--not` drops products with the word; a word inside a longer word matches |
| 26 | Deals in results | A search result carries its deals without a `deals` call |
| 27 | Working list, merge | A product found only by the helper is on the list, and `list check` fails until it has an outcome (the trials' missed salmon) |
| 28 | Working list, bulk | `list mark LINE reject --match WORD --reason TEXT` marks every matching row; `reject` without `--reason` stops |
| 29 | Working list, unsure | An unsure product cheaper than the choice, not marked `--show`: `list check` fails |
| 30 | Working list, blind | `list show` hides the helper's rows until a `--by me` search exists for the line |
| 31 | Working list, totals | `list total` matches a hand sum, adds delivery, counts no `--offer` product, gives `common_items` over the lines every store has, and refuses while `list check` fails |
| 32 | Saved lists resolve | Every confirmed code in `products.json` is found in each store where it is listed (offline: 5,907 store rows on 16 December, 0 missing) |
| 33 | List words | Each list's words find at least 90% of its confirmed store rows, so upkeep can work |
| 34 | Basket | Every listed code comes back in every listed store with today's shelf price, or is named gone; every deal covering it is attached and summarised once |
| 35 | Basket starts the list | Listed products are accepted or unsure; nothing else is open |
| 36 | Upkeep, new | A matching code taken off a list is reported new, and `list check` fails until it has an outcome; an unlikely new product is counted apart and does not block |
| 37 | Upkeep, gone | A listed code missing from its store is reported gone |
| 38 | Save | An accepted new code goes back into its list; a new list keeps its words, items and rejected matches |
| 39 | Save, read-only file | Exit 3, entry printed for memory |
| 40 | Known basket | The basket data for the trial's 12 lines contains every product and deal of the hand-checked answer. The trial's hand-checked answer is not in the repo; the test checks the products and deals of `WORKED-EXAMPLE.md` (4 of the 12 lines) |
| 41 | Branch, not sub-chain | `...-001-732-...` parses as branch 732; a folder holding only that Rami Levy file leaves branch 039 FAILED |
| 42 | Basket output | Default output is a flat table with one tag legend and no code lists inside deals; every deal on a cell is a usable ref, a store note or a not-usable club or coupon entry (none hidden); the 12-line trial basket is under 100 KB |
| 43 | Ways with deals | A "2 for ₪X" deal on smaller packs appears as a way to reach a larger amount, with the calculation and the price per item |
| 44 | Large pack | One amount for every store, set by the largest pack sold, printed in the line header |
| 45 | Frozen or thawed | A store whose only product for a meat line is thawed or frozen has no counted way; choosing a product unsure by `unsure_tags` fails `list check` |
| 46 | Tuna type | A tuna whose type is not stated is unsure and absent from the ways |
| 47 | Kebab mix | Ground beef for kebab or hamburger carries the `mix` tag |
| 48 | Schnitzel | Raw unbreaded chicken schnitzel counts (`sliced` not in `unsure_tags`); unclear breading or meat is unsure |
| 49 | Club by text | A Shufersal "תו זהב" deal is listed as a club deal, not usable |
| 50 | Count to weight | A count of loose produce becomes count × the weight in `unit_weights_g` |
| 51 | Impossible size | Royal 32 rolls at 17 m and AM:PM toilet paper at ₪0.00 a metre show unknown |
| 52 | Local split | `list total` gives the cheapest local split and each local store alone, with the "Walking:" line |
| 53 | Empty disk | A run in a fresh empty folder with no earlier files works and reads no earlier run |
| 55 | Portal sign-in | Sign-in without the token is reported "not signed in", not "no files"; with the token the file list is read |
| 56 | ZIP named .gz | A Rami Levy `pricefull...-039-....gz` file whose content starts with `PK` is read as ZIP; the newest day is picked by the date in the name |
| 57 | Skip | `--skip RL`: no check failures for RL; RL absent from totals, `common_items` and the walking line, and named once |
| 58 | Clubs by chain | `--clubs shufersal:1` makes Shufersal's club-1 deals usable there only; `--clubs 1` stops with exit 2; `basket --help` prints help |
| 59 | Counts | `4u` on a pack with no count in its name counts it as one item; `2` on a 4-pack shows "4 items" |
| 60 | Common size | A count with no size ranks packs of `common_size` first and lists other sizes apart with the difference |
| 61 | Check from the start | The first `list check` reports every failure; an unsure choice fails until accepted; a cheaper unsure product is found by cost of the amount, not per unit |
| 62 | Quantity units | `list choose` echoes kilos or packs, and refuses `--qty 1.5` for a pack |
| 63 | Check size | The Lipton tea row carries Z and the green tea `large` amount is not set by it alone |
| 54 | Blocked host | A proxy 403 on one host: exit 4, message names that host and the three hosts to allow; a store's own HTTP error stays a FAILED store |

## `tests/` folder

One JSON file per product group, built from the confirmed reference lists of the blind search tests on the 15 December files: `first-12.json`, `user-14.json`, `tea-spices.json`, `pantry.json`, `dairy-fresh.json`, `fruit-cleaning.json`. Each line has `confirmed` products per store (barcode and name, checked by hand) and `unclear` products kept apart, which never count for or against a search. `tea-spices.json` has no unclear list; none was kept for that group. 
Results, share of confirmed products found, one agent alone / two combined: first 12: 95.2-99.3% / 99.4% (both missed the cheapest AM:PM spaghetti); user's 14: 97.1-97.3% / 98.2% (no confirmed cheapest missed combined); tea and spices: 96.9-98.0% / 98.5%; pantry: 98.2-98.8% / 99.8%; dairy and fresh: 89.2-99.0% / 99.3%.

Full-basket trials (12 lines): two runs recommended different stores, ₪20.55 apart. ₪13.25 of the gap came from products or deals the losing run's helper had found and nobody merged; a third run left out a cheaper salmon its helper had found. This is why the working list exists. The helper took 11 minutes and a whole run 21.

Products and barcodes change over time, so a confirmed product missing from today's files is reported as gone, not as a miss.

## Unproven

- **Shufersal change files cumulative?** Test: download the newest price change file twice, an hour apart, and check that the second holds every row of the first. If it does, rule 2's flag can be dropped.
- **Do change files remove products?** No removal was seen. Check whether a status field marks one.
- **Tiv Taam** published no change files on 15 Dec. Unknown whether it ever does.
- **Reward meaning** tables come from one day's files. Each new reward type, chain or format goes into the table only after its text is checked against its fields.
- **Reach from outside Israel.** Duet's computer reached Shufersal and the portal (16 December). A GitHub runner is untested. Carrefour will probably refuse them; it then stays FAILED, or needs a computer in Israel.
- **Duet:** Rami Levy's sign-in, Shufersal Online, deal and change files, a bundled script, memory and a silent scheduled task are untested (`DUET-TEST.md`).
- **The 10% count-drop limit** is a first guess, to be set after a week of runs.
- **Helpers.** Whether the agent can start a helper that runs `search --by helper` on the same working list is unknown; without one, the agent runs the second search itself with new words.
- **Shared-barcode test** (rule 15) is a first rule; check it against the tests' cross-store matches before relying on it.
- **Upkeep words.** `other_matches` grows with broad words (about 9,000 codes across 82 lists today). Whether new products show up in time, and how often a list needs a full search again, is unknown until the lists have aged.
- **Basket output size.** About 81 KB for 12 lines. Lines whose list is much wider than the line (cottage for "cottage 5%", milk for "milk 3%") carry rows the agent will not choose, and their ways may show other fats or sizes first.
- **Count from names.** Item counts (bags, rolls, cans) are read from names; with `Nu` a pack whose name states no count is one item (rule 27).
- **"Far out of line"** (rule 31) is a first measure (a third or three times the median); it only adds a tag.
- **Reward types outside the table.** On 15 and 16 December Shufersal, Tiv Taam and AM:PM also used types 0 and 12, and Rami Levy type 9 (thousands of rows, most of them in store-wide deals). They pass through as `unknown`, are counted, and are not computed in `ways`: the agent reads them. Each needs its text checked against its fields before it joins the table.
- **Schnitzel breading.** A name with "טרי" or "פרוס" is taken as unbreaded; one with neither stays unsure. Whether any fresh schnitzel sold this way is breaded is unchecked.

## Known limits (16 December, can wait)

Seen in the third review and while fixing its findings.

- **Wrong sizes in the files.** A size the file gets wrong but within ten times of the line's price per kilo is trusted (Rami Levy toothpaste 7290108353358 "500 ml" at 15.10).
- **Name sizes** are read only when the file counts items, or when the file's size is out of line; a name that says "8 kg" while the file says 9 kg keeps the file's 9 kg and carries a doubt (laundry powder).
- **Grams as millilitres** is exact only for water-like foods; oil, honey and toothpaste differ by up to a third.
- **Deal text sizes and brands** are matched by number and Latin letters only; a Hebrew brand in the text ("סנו", "תנובה") is not checked against the product.
- **Single items.** "ביחידה בודדת" in a name is not read as a count of one; such a product stays under count unknown.
- **Tier words** other than פלטינה and פלטינום (gold, VIP) are not yet told apart from product names.
- **The sweep's** cheaper-product check reads its own sizes and skips products whose count is unknown or that are measured in packs.
- **Mixes across kinds.** The ways do not always mix two products of a line: 3 kg of oranges at Shufersal showed 19.70, and 17.70 with juice oranges mixed in.
- **Whole pieces** are treated as divisible above their minimum weight (2 kg of a 1.4-1.8 kg fillet).
- **By-weight minimums.** When a deal's text says 3 kg and its fields say 2.5 kg, 2.5 kg is counted with no doubt shown.
- **`list choose --add`** twice with the same product adds it twice, with no warning.
- **Common size** of dishwasher tablets and foil is one unit; garlic with no amount becomes 1 kg.
- **Saved files.** The cache is not checked against files changed later on disk, and `update` does not download a damaged saved file again.
- **`products WORD --data DIR`** exits 2, and `--json` leaves out whole pieces.
- **Text sizes meant for another product.** Paprika deal 4702850 is left out because its "180 g" belongs to turmeric and cumin; it is still listed with its text. Hand soap named "3*500" without a unit is not read.
- **Toilet paper by weight.** "32ג" means 32 rolls but is read as grams when the amount is in kilos. Ask for rolls or packs.
- **"Could be cheaper"** does not compare grams with millilitres, and can label a product with a wrong file size as cheaper per kilo.
