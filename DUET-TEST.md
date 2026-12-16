# Duet test

## Results so far (tested by the user, 16 December 2026)

- **Python runs:** 3.13.18 on Linux x86_64. Which third-party packages exist is unknown, so the script uses the standard library only.
- **Files do not stay:** Duet states that its computer is wiped after a period without activity. The script works from an empty disk on every run.
- **Network:** through an allowlist the user sets. With `prices.shufersal.co.il`, `pricesprodpublic.blob.core.windows.net` and `url.publishedprices.co.il` allowed, code reached them. A host not allowed fails with "ProxyError: Tunnel connection failed: 403 Forbidden". `raw.githubusercontent.com` also answers.
- **Real downloads parsed:** Shufersal 011 with 5,631 items, Tiv Taam 073 with 4,715, AM:PM 578 with 4,795.

Design chosen: the agent runs the script (`BUILD-SPEC.md`, "Design").

The dot (tested the same day) has reached all three hosts, Rami Levy Online 039 included, with the reference sign-in code. Duet has not tried Rami Levy's sign-in yet: test A. Send the script to an agent only as a file; code pasted into a chat can have its URLs turned into Markdown links, which breaks it.

## Still to test

Send each message whole. Write down the exact words of any failure.

### Test A: Rami Levy and Shufersal Online

> Using Python code, not your browser:
> 1. On https://url.publishedprices.co.il sign in with the public user name RamiLevi and an empty password, open the file list, and paste how many files it lists and the name of the newest file that starts with PriceFull and contains 039.
> 2. Open https://prices.shufersal.co.il/FileObject/UpdateCategory?catID=2&storeId=413, download the newest full price file it links to, and paste how many items it holds.

- **Pass:** a file count and a file name for step 1 (on 15 December the portal listed hundreds of Rami Levy files); an item count for step 2 (about 15,600 on 15 December).
- **Fail:** an error or a status like `403`. A "ProxyError ... 403 Forbidden" means a host is missing from the allowlist: note which host.

RamiLevi is a public name with no password; it is not your account.

### Test B: deal files and change files

> Using Python code: for Shufersal store 11 (catID 4 on the same site) and for Tiv Taam and AM:PM on url.publishedprices.co.il (public users TivTaam and doralon, empty password), download today's newest full deal file (PromoFull) and paste how many deals each holds. Then for AM:PM, list today's price change files (names starting with Price but not PriceFull) and paste how many there are.

- **Pass:** a deal count for each of the three stores and a number of change files.
- **Fail:** an error; note which store and step.

### Test C: a script inside an uploaded skill

Upload the skill ZIP in Claude's settings, then send:

> Use the grocery-compare skill. Run its script with `--help` and paste the first ten lines of the output.

- **Pass:** the script's help text.
- **Fail:** Duet cannot find the script, cannot run it, or describes it without running it.

### Test D: memory

> Remember under "Groceries": I buy Tnuva cottage 5%.

In a new conversation:

> What do you remember about my groceries?

- **Pass:** the fact comes back.
- **Fail:** it does not.

### Test E: can a scheduled check stay silent?

> Set up a task that runs every day at 9:00 Israel time. Each time, check whether today is the 31st of the month. If it is not, do nothing and send me nothing at all: no message, no notification, no "nothing to report".

Watch for two days.

- **Pass:** no message and no notification on either day, and the task list shows the task ran.
- **Fail:** any message, such as "Today is not the 31st". Also a fail: the task did not run.

Then send:

> Delete the daily task that checks for the 31st.

Scheduled tasks stop when the plan's usage limit is reached, unless usage credits are on. If test E fails, the deal watch posts a short line on quiet days with notifications set to quiet.

Send all results back, with the exact words of any failure.
