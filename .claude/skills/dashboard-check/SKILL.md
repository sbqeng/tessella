---
name: dashboard-check
description: Start the Tessella dashboard on real data, open it in the browser, and check that pages load, links and buttons work, nothing changes on a GET, test reports open on their own port, and the page reads well on a phone and in dark mode. Use after a change to src/tessella/queue, src/tessella/report, the HTML template, or when someone says a page looks wrong, a link is dead or a button does nothing.
---

# Dashboard check

Tests prove the routes answer. Only looking proves the page makes sense to a person ("90s
design", "no buttons to decide", "link does not open" were all found by looking).

## Start it

The dashboard needs the demo data from a triage (see `demo-cycle`). Start it from the demo shop
folder, in the background, on a spare port:

```bash
cd examples/demo_shop && ../../venv/bin/tessella queue --port 18484
```

(Port 18485 serves the test reports.) The built-in browser can open `http://127.0.0.1:18484`.

## Check, in this order

1. **Loads:** `/` and `/report` answer 200 and show the failures; no console errors
   (`read_console_messages`).
2. **Every failure opens:** click a few; the panel shows the full ticket (all required fields),
   the screenshots, the evidence and one decision control (a list and one button).
3. **Links:** the Allure link opens the report on port 18485; the board column links to the
   ticket; the dashboard's own address does not serve reports (`/reports/0/` is a 404 there).
4. **GET changes nothing:** reload pages a few times; no decision, filing or check against the
   board happens (see the case list before and after).
5. **Deciding:** approve one failure on a copy of the data; the next failure opens; the decision
   appears under "Recently decided". Dragging a Board card asks to confirm.
6. **Wrong requests refuse:** a POST without the form token gets 403; a request with a foreign
   `Host` header gets 400.
7. **Looks right:** take screenshots at desktop and phone width (`resize_window` mobile) and in
   dark mode. Text readable, no horizontal scroll, buttons reachable, nothing overlapping.
8. **Saved report:** `tessella report` writes a page with no token and read-only controls.

## Report

What you checked, a screenshot of anything wrong, and the fix with its test. Stop the server
when done and put the browser back to its desktop size.
