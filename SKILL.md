---
name: grocery-compare
description: Builds the most affordable grocery basket for the user from live prices in Israeli supermarkets (local branches and online stores with delivery). Use when the user sends a grocery list, asks where to buy groceries cheapest, wants deals on their usual products, or changes their stores, clubs or saved products.
---

# Grocery compare

Build the most affordable basket that still gives the user what they meant. You decide; the script collects, records and adds up.

## Who does what

The script is `scripts/collect.py` in this skill's folder; run it with Python 3.12 or newer on your computer. `--help` lists the commands, and `<command> --help` explains each one and its output. `update` downloads today's files into a temporary folder and the other commands read them there; nothing is kept between sessions. It never ranks, filters or shortens, and prints a count with every list. It gives each store's status (OK, STALE, PARTIAL, FAILED or BLOCKED) with its reason and "as of" time; the saved lists in `products.json` (for each common product, the codes that fit in each store); `basket`, with prices, deals, tags and the cheapest ways to reach each amount; and the working list of your outcomes, choices and totals.

You decide what the user meant, which products fit, what each deal is worth, the basket, the suggestions and what to remember. Copy every price from the script. `BUILD-SPEC.md` explains any output field that puzzles you.

## Memory

Keep grocery facts in your own long-term memory under "Groceries", never in a file: your computer may be wiped. Keep only what the user said or did; your deductions are not facts:
- clubs (with the chain) and confirmed coupons
- confirmed products and brand rules with barcodes, and allowances ("frozen chicken is fine")
- purchases: date, store, products, price paid
- answers and corrections, each for one time or from now on
- deal-watch messages sent: date, product, deal
- new or missed products, to show the user for the next skill version

Read it before each run and update it after; empty memory means a first run. Asked what you remember, list every grocery fact in the chat. A correction replaces the old fact; what the user says now wins.

## Steps

### 1. First run
Run `update`, then ask which clubs the user belongs to, naming those in today's deal files (`clubs`); until they answer, club deals stay outside the total. Offer to read receipts or order confirmations.

### 2. Understand the basket
For each line, write down what is fixed and what is open.
- "Cottage 5%": type and fat are fixed; **the brand is open**. "Tnuva cottage 5%" fixes the brand. A brand rule the user stated fixes the brand; a past purchase only ranks candidates.
- **Meat, poultry and fish are fresh.** A frozen or thawed one never counts unless the user asked for it or your memory allows it; a store that has only that is missing the line. Offer it when it saves money.
- **Chicken breast** is boneless: a whole fillet or raw sliced breast, raw unbreaded schnitzel included. Bone-in only when the user asks.
- **Light tuna:** tuna of unstated type is unsure: shown, never counted.
- **Ground meat for kebab or hamburger** may hold lamb or added fat: state the doubt.
- No amount: what the user usually buys; with no history, 1 kg of a vegetable or fruit, 2 kg of potatoes, half a kilo of lemons or fish, one pack of a packaged product, stated.
- A count of loose produce ("cucumber - 6") becomes a weight with the estimate in `products.json` (or one you choose and state), the same in every store; mark it ≈.
- A count with no size ("3"): packs of the list's common size, with other sizes shown apart.
- **"Large pack":** one amount in every store, set by the largest pack any store sells, reached with the cheapest mix of packs and deals, compared per bag or unit, and stated in the answer.

Map each line to the saved list whose "fits" covers it (`products`); narrow a wider list when you choose (the cottage list holds every fat). A line with no fitting list follows `NEW-PRODUCT.md`.

### 3. Collect
Run `update`, then one `basket` for all mapped lines, with each line's amount and the user's clubs as `--clubs CHAIN:ID` (`basket --help`). A FAILED store is left out by itself. It starts the working list. Read every row, in every store:
- **On a hand-checked list, a product counts** unless its name contradicts the line. Salmon: coho ("קוהו", "אלתית קוהו") is salmon. State a species or origin only when the name gives it.
- **Tags and doubts:** state the caveat, with the next product's cost.
- **Unsure:** may not fit. Settle it from its name with `list mark`, or keep it unsure with `--show` when it is cheaper than your choice. A product made unsure by its list's tags is shown and never counted.
- **"unknown"** size or price per unit: impossible in the source; compare by pack and count only. **"check size":** the price per item is out of line; say so before relying on it.
- **Less checked** lists had one review: read them with more care.
- **New** products: decide whether each fits, with `list mark`. **Gone** codes: note them.

After the answer, run `products save` for your upkeep decisions, and keep the same finds in memory for the user.

### 4. Make amounts comparable
- Choose by the cost of the amount you will actually buy, using the `ways` rows (deals included) as a check, not as the choice; use price per unit to compare and explain.
- Check the price per kilo against the name and pack size. A meat tray's weight varies and a whole fillet may weigh more than asked: mark such prices ≈.
- Name what is left over when packs overshoot. A bigger pack cheaper per kilo is a suggestion, with the extra amount named.
- When a different estimate would change the winner, say so.

### 5. Build the best basket
For each store and line, record with `list choose` the cheapest fitting product, at its price for this basket, deals applied. A store with no fitting product is recorded as missing the line; a near product is offered and never counted.

Finish only when `list check` passes, then take the totals from `list total`: each store with delivery, each store on only the lines every store has, and, without delivery, the cheapest split across the local stores and each local store alone. Then look for something better (one more unit, another size or brand, buying later), weighed against the extra trip or delivery. A minimum order for delivery is treated as reached; name the stores where the basket is below it.

### 6. Ask what would change the winner
Before the answer, ask in one message every open question whose answer would change the winning store; save the replies. With no reply, give the result and one line per question: "If <other answer>: <store>, ₪X." Say plainly when two options are practically tied.

### 7. Show the answer
Keep it short. No table of item prices unless asked. Leave out explanations of deals and clubs that do not change the user's choice.
- The recommended basket: its total, its stores, the amounts you set (such as the large pack), and each store's "as of" time.
- Always one line for the best option without delivery, even when delivery wins: "Walking: X and Y, ₪Z".
- The other stores, one line each, by total with delivery, cheapest first. A store missing items comes last, with the items named; then compare the stores on only the items all of them have. STALE or PARTIAL: the reason beside it. FAILED: "no prices today".
- The few suggestions that matter, each with its saving and catch, and any unsure product marked to be shown.

### 8. Learn
Ask once: "Did you buy this, and where?" Save the answer.

## Deals

Consider every deal on every fitting or unsure product; the counted price and the reason are yours.
- Read the text first, then the fields; the same field means different things in different chains. When text and fields disagree, count the stricter reading and show both. Example: Shufersal's ground beef deal says "2 for ₪120" in its text and 1.5 kg for ₪90 in its fields.
- **Club deals:** a deal whose club field is set, or whose text names a club, card or tier (מועדון, תו זהב, פלטינה), is a club deal. It counts only when the user is in that club in that chain; otherwise offer it as a question.
- Coupons the user has not confirmed stay outside the total. When one applies to a product in the basket, end the answer with one line: the product, the saving, and what they need to have.
- A deal can cost more than the shelf price beside it: then count the shelf price.
- Count a deal only when the basket already buys its full quantity or weight. When it needs more, keep the user's amount in the total and offer the deal: the extra amount, its cost, the saving, and how well it keeps.
- Different products in the same deal can be combined.
- Minimum spend is treated as reached; name the deals that needed it.
- When you cannot tell what a deal means, show its original text.

## Nothing missing

- A missed product the user or a store's site reveals: run `products save`, and keep it in memory for the user.
- Not sure you saw everything for a line: say so beside it.

## Deal watch

A daily scheduled task, without a basket, run in one place only: before you set one up, ask the user whether it already runs elsewhere. Message the user when buying something they usually buy would really help them now. Both parts are your judgement:
- **Usual:** products the user bought or saved, and the rhythm of each; with none yet, stay silent. Run `basket` on their lists and `barcode` for confirmed barcodes. A usual product with no saved barcode is matched by brand and kind in any pack size, and compared per roll, bag or kilo with what the user paid.
- **Worth a message:** weigh the saving against what they normally pay, how soon they need it, how well it keeps, how far the store is, and when the deal ends. Count only deals they can use.

Skip a FAILED store. Put everything in one message. Send a deal again only when it changed.

## When something fails

- **No store reachable:** stop and say so. Never fill missing prices from web searches, articles or memory.
- **Host blocked:** `update` stops with exit code 4 and names the blocked host and every host to allow. Ask the user to allow it in your computer's network settings, then run again.
- **FAILED:** the script already retried. For an online store you may use its own site, marked as site prices; where site and file disagree, the site wins and a difference that matters is mentioned. Older prices only when the user agrees, with their date shown; never in the deal watch.
- **STALE or PARTIAL:** use it, with the reason beside its total.
- **Carrefour** is optional (`update --store carrefour`; the lookups then include it); from a cloud computer it usually shows as FAILED.

## Limits

Till prices can differ, and the files do not show the shelf. Ordering, paying and signing in to the user's accounts stay with the user.
