"""Command line: python -m skyforge <command>

Commands
  init-db             create tables
  source              find new businesses (Google Places)
  audit               check websites and find emails
  score               score audited leads
  draft               write emails for qualified leads (needs approval on the dashboard)
  send                send approved emails within today's limit
  inbox               read replies and bounces
  followup            draft answers to replies and nudges for quiet conversations (need approval)
  report daily|weekly email a report to REPORT_EMAIL
  run                 one full cycle: inbox, followup, source, audit, score, draft, send
  dashboard           start the web dashboard on http://localhost:8000
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from skyforge import audit, db, drafting, followup, inbox, reports, scoring, sender, sourcing


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="skyforge", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db")
    src = sub.add_parser("source")
    src.add_argument("--max-calls", type=int, default=20)
    au = sub.add_parser("audit")
    au.add_argument("--limit", type=int, default=40)
    au.add_argument("--no-pagespeed", action="store_true")
    sub.add_parser("score")
    dr = sub.add_parser("draft")
    dr.add_argument("--limit", type=int)
    sub.add_parser("send")
    sub.add_parser("inbox")
    sub.add_parser("followup")
    rp = sub.add_parser("report")
    rp.add_argument("kind", choices=["daily", "weekly"])
    run = sub.add_parser("run")
    run.add_argument("--max-calls", type=int, default=10)
    run.add_argument("--no-send", action="store_true")
    dash = sub.add_parser("dashboard")
    dash.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    dash.add_argument("--host", default="0.0.0.0")
    args = p.parse_args(argv)

    db.init()
    step_errors = 0

    def step(name, fn, *a, **kw):
        nonlocal step_errors
        try:
            return fn(*a, **kw)
        except Exception:
            logging.exception("Step %s failed", name)
            step_errors += 1
            return None

    if args.cmd == "init-db":
        print("Database ready")
    elif args.cmd == "source":
        print(sourcing.run(max_calls=args.max_calls), "new leads")
    elif args.cmd == "audit":
        print(audit.run(limit=args.limit, use_pagespeed=not args.no_pagespeed), "audited")
    elif args.cmd == "score":
        print(scoring.run())
    elif args.cmd == "draft":
        print(drafting.run(limit=args.limit), "leads drafted")
    elif args.cmd == "send":
        print(sender.run(), "sent")
    elif args.cmd == "inbox":
        print(inbox.run())
    elif args.cmd == "followup":
        print(followup.run())
    elif args.cmd == "report":
        print(reports.send(args.kind))
    elif args.cmd == "run":
        step("inbox", inbox.run)
        step("followup", followup.run)
        step("source", sourcing.run, max_calls=args.max_calls)
        step("audit", audit.run)
        step("score", scoring.run)
        step("draft", drafting.run)
        if not args.no_send:
            step("send", sender.run)
    elif args.cmd == "dashboard":
        import uvicorn

        uvicorn.run("skyforge.web.app:app", host=args.host, port=args.port)
    return 1 if step_errors else 0


if __name__ == "__main__":
    sys.exit(main())
