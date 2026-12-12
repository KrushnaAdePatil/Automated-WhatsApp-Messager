"""Command-line interface for Automated WhatsApp Messenger."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time
from typing import Any

from .analytics import build_analytics_report, seed_demo_data
from .config import AppConfig
from .scheduler import MessengerService, SchedulerWorker
from .validators import ValidationError, detect_local_region
from .workflows import (
    export_dispatch_report_csv,
    import_contacts_csv,
    seed_business_templates,
)


def _parse_vars(raw_vars: list[str] | None) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for item in raw_vars or []:
        if "=" not in item:
            raise ValidationError(f"Variable '{item}' must be in key=value format.")
        k, v = item.split("=", 1)
        result[k.strip()] = v.strip()
    return result


def _resolve_target_args(args: argparse.Namespace) -> tuple[str, Any]:
    if getattr(args, "to", None):
        return "phone", args.to
    if getattr(args, "contact_id", None) is not None:
        return "contact", str(args.contact_id)
    if getattr(args, "group", None):
        return "group", args.group
    if getattr(args, "wa_group", None):
        return "whatsapp_group", args.wa_group
    if getattr(args, "bulk", None):
        return "bulk_phones", args.bulk
    raise ValidationError("Specify a target with --to, --contact-id, --group, --wa-group, or --bulk.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whatsapp-messenger",
        description="Automated WhatsApp Messenger (Selenium / PyWhatKit) CLI",
    )
    parser.add_argument("--data-dir", help="Override data directory (default: ./data)")
    parser.add_argument(
        "--country",
        default=detect_local_region(),
        help="Default ISO country code for phone numbers (auto-detected from locale/timezone)",
    )
    parser.add_argument(
        "--headless", action="store_true", help="Run Selenium Chrome in headless mode"
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="Enable verbose logging"
    )

    sub = parser.add_subparsers(dest="command", required=True)

    # send (immediate)
    p_send = sub.add_parser("send", help="Send a message or media attachment immediately")
    _add_dispatch_args(p_send, scheduled=False)

    # schedule
    p_sched = sub.add_parser("schedule", help="Schedule a future or recurring message/reminder")
    _add_dispatch_args(p_sched, scheduled=True)

    # worker
    p_worker = sub.add_parser("worker", help="Run the persistent scheduler worker")
    p_worker.add_argument("--poll-sec", type=float, default=2.0, help="Polling interval in seconds")
    p_worker.add_argument("--once", action="store_true", help="Process due jobs once and exit")

    # web
    p_web = sub.add_parser("web", help="Launch the Web Dashboard and REST API")
    p_web.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_web.add_argument("--port", type=int, default=5000, help="Bind port (default: 5000)")
    p_web.add_argument(
        "--no-scheduler",
        action="store_true",
        help="Disable background scheduler inside web server",
    )

    # contact
    p_contact = sub.add_parser("contact", help="Manage contacts and CSV imports")
    c_sub = p_contact.add_subparsers(dest="contact_cmd", required=True)
    c_add = c_sub.add_parser("add", help="Add or update a contact")
    c_add.add_argument("--name", required=True)
    c_add.add_argument("--phone", required=True)
    c_add.add_argument("--email", default="")
    c_add.add_argument("--tags", default="", help="Comma-separated tags")
    c_list = c_sub.add_parser("list", help="List contacts")
    c_list.add_argument("--search", default="")
    c_opt_out = c_sub.add_parser("opt-out", help="Mark contact as opted out (DND)")
    c_opt_out.add_argument("contact_id", type=int)
    c_opt_in = c_sub.add_parser("opt-in", help="Re-enable contact messaging")
    c_opt_in.add_argument("contact_id", type=int)
    c_imp = c_sub.add_parser("import-csv", help="Import contacts from a CSV file")
    c_imp.add_argument("csv_path")
    c_imp.add_argument("--group", help="Optional group name to assign imported contacts")

    # group
    p_group = sub.add_parser("group", help="Manage bulk recipient groups")
    g_sub = p_group.add_subparsers(dest="group_cmd", required=True)
    g_create = g_sub.add_parser("create", help="Create a recipient group")
    g_create.add_argument("name")
    g_create.add_argument("--description", default="")
    g_create.add_argument("--wa-group-name", default="")
    g_sub.add_parser("list", help="List groups")
    g_add = g_sub.add_parser("add-member", help="Add contact to group")
    g_add.add_argument("group")
    g_add.add_argument("contact_id", type=int)
    g_rem = g_sub.add_parser("remove-member", help="Remove contact from group")
    g_rem.add_argument("group")
    g_rem.add_argument("contact_id", type=int)
    g_show = g_sub.add_parser("show", help="Show group members")
    g_show.add_argument("group")

    # template
    p_tpl = sub.add_parser("template", help="Manage message templates")
    t_sub = p_tpl.add_subparsers(dest="tpl_cmd", required=True)
    t_seed = t_sub.add_parser("seed", help="Install built-in business templates")
    t_seed.add_argument("--overwrite", action="store_true")
    t_create = t_sub.add_parser("create", help="Create or update a template")
    t_create.add_argument("--name", required=True)
    t_create.add_argument("--body", required=True)
    t_create.add_argument("--category", default="general")
    t_create.add_argument("--media", default="")
    t_sub.add_parser("list", help="List templates")

    # job
    p_job = sub.add_parser("job", help="Inspect, run, cancel, or export scheduled jobs")
    j_sub = p_job.add_subparsers(dest="job_cmd", required=True)
    j_list = j_sub.add_parser("list", help="List jobs")
    j_list.add_argument("--status", default=None)
    j_show = j_sub.add_parser("show", help="Show job details and dispatch items")
    j_show.add_argument("job_id", type=int)
    j_run = j_sub.add_parser("run", help="Run a job immediately")
    j_run.add_argument("job_id", type=int)
    j_cancel = j_sub.add_parser("cancel", help="Cancel a scheduled job")
    j_cancel.add_argument("job_id", type=int)
    j_exp = j_sub.add_parser("export-csv", help="Export dispatch report to CSV")
    j_exp.add_argument("job_id", type=int)
    j_exp.add_argument("output_path")

    # metrics
    sub.add_parser("metrics", help="Show delivery reliability metrics and recent logs")

    # analytics
    p_ana = sub.add_parser("analytics", help="Run full delivery & time-series data analysis")
    p_ana.add_argument("--days", type=int, default=14, help="Lookback window in days")

    # demo-seed
    sub.add_parser("demo-seed", help="Populate sample contacts, groups, and dry-run messages")

    return parser


def _add_dispatch_args(p: argparse.ArgumentParser, *, scheduled: bool) -> None:
    p.add_argument("--title", default="", help="Job or campaign title")
    p.add_argument("--to", help="Individual recipient phone number")
    p.add_argument("--contact-id", type=int, help="Saved contact ID")
    p.add_argument("--group", help="Saved recipient group name or ID")
    p.add_argument("--wa-group", help="Direct WhatsApp Web group chat name or invite ID")
    p.add_argument("--bulk", help="Comma-separated list of phone numbers")
    p.add_argument("--message", "-m", default="", help="Message or caption text")
    p.add_argument("--template", help="Template name to render")
    p.add_argument("--media", help="Path to image, video, audio, or document attachment")
    p.add_argument("--var", action="append", help="Template variable in key=value format")
    p.add_argument(
        "--engine",
        choices=["selenium", "pywhatkit", "mock"],
        default="selenium",
        help="Dispatch engine (default: selenium)",
    )
    p.add_argument(
        "--type",
        dest="job_type",
        choices=["message", "reminder", "campaign"],
        default="reminder" if scheduled else "message",
    )
    p.add_argument("--retries", type=int, default=None, help="Max delivery retries")
    p.add_argument("--delay-min", type=float, default=None, help="Min seconds between bulk sends")
    p.add_argument("--delay-max", type=float, default=None, help="Max seconds between bulk sends")
    p.add_argument("--ignore-opt-out", action="store_true", help="Send even if opted out")
    if scheduled:
        p.add_argument(
            "--at",
            required=True,
            help="Scheduled local or ISO time (e.g. '2026-12-10 18:30')",
        )
        p.add_argument(
            "--recurrence",
            default="none",
            help="none, hourly, daily, weekly, monthly, or interval_minutes:<N>",
        )
        p.add_argument("--until", default=None, help="Optional recurrence end timestamp")


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    cfg_kwargs: dict[str, Any] = {
        "default_country_code": args.country,
        "headless": args.headless,
    }
    if args.data_dir:
        cfg_kwargs["base_dir"] = args.data_dir
    config = AppConfig(**cfg_kwargs)

    if args.command == "web":
        from .web.app import create_app

        app = create_app(config, start_scheduler=not args.no_scheduler)
        print(f"Starting Automated WhatsApp Messenger Dashboard at http://{args.host}:{args.port}")
        app.run(host=args.host, port=args.port, debug=False, use_reloader=False)
        return 0

    service = MessengerService(config)
    try:
        if args.command in {"send", "schedule"}:
            target_type, target_value = _resolve_target_args(args)
            variables = _parse_vars(args.var)
            title = args.title or f"{args.job_type.title()} -> {target_type}:{target_value}"
            kwargs: dict[str, Any] = {
                "title": title,
                "target_type": target_type,
                "target_value": target_value,
                "message_body": args.message,
                "job_type": args.job_type,
                "engine": args.engine,
                "template_name": args.template,
                "media_path": args.media,
                "variables": variables,
                "max_retries": args.retries,
                "delay_min_sec": args.delay_min,
                "delay_max_sec": args.delay_max,
                "respect_opt_out": not args.ignore_opt_out,
            }
            if args.command == "send":
                job = service.send_now(**kwargs)
            else:
                kwargs["scheduled_at"] = args.at
                kwargs["recurrence"] = args.recurrence
                kwargs["recurrence_end_at"] = args.until
                job = service.schedule_message(**kwargs)
            _print_json(job)
            return 0

        if args.command == "worker":
            worker = SchedulerWorker(service, poll_interval_sec=args.poll_sec)
            if args.once:
                processed = worker.run_once()
                _print_json({"processed_jobs": len(processed), "jobs": processed})
                return 0

            stop_requested = False

            def _handle_sig(_signum: int, _frame: Any) -> None:
                nonlocal stop_requested
                stop_requested = True

            signal.signal(signal.SIGINT, _handle_sig)
            signal.signal(signal.SIGTERM, _handle_sig)
            worker.start()
            print(f"Scheduler worker running (poll={args.poll_sec}s). Press Ctrl+C to stop.")
            while not stop_requested:
                time.sleep(0.5)
            worker.stop()
            return 0

        if args.command == "contact":
            if args.contact_cmd == "add":
                tags = [t.strip() for t in args.tags.split(",") if t.strip()]
                _print_json(
                    service.db.upsert_contact(
                        args.name,
                        args.phone,
                        email=args.email,
                        tags=tags,
                        default_region=config.default_country_code,
                    )
                )
            elif args.contact_cmd == "list":
                _print_json(service.db.list_contacts(search=args.search))
            elif args.contact_cmd == "opt-out":
                _print_json(service.db.set_contact_opt_out(args.contact_id, True))
            elif args.contact_cmd == "opt-in":
                _print_json(service.db.set_contact_opt_out(args.contact_id, False))
            elif args.contact_cmd == "import-csv":
                _print_json(import_contacts_csv(service, args.csv_path, group_name=args.group))
            return 0

        if args.command == "group":
            if args.group_cmd == "create":
                _print_json(
                    service.db.create_group(
                        args.name,
                        description=args.description,
                        whatsapp_group_name=args.wa_group_name,
                    )
                )
            elif args.group_cmd == "list":
                _print_json(service.db.list_groups())
            elif args.group_cmd in {"add-member", "remove-member", "show"}:
                grp = (
                    service.db.get_group(int(args.group))
                    if args.group.isdigit()
                    else service.db.get_group_by_name(args.group)
                )
                if not grp:
                    raise ValidationError(f"Group '{args.group}' not found.")
                if args.group_cmd == "add-member":
                    service.db.add_contact_to_group(grp["id"], args.contact_id)
                    _print_json(service.db.get_group(grp["id"]))
                elif args.group_cmd == "remove-member":
                    service.db.remove_contact_from_group(grp["id"], args.contact_id)
                    _print_json(service.db.get_group(grp["id"]))
                else:
                    _print_json(grp)
            return 0

        if args.command == "template":
            if args.tpl_cmd == "seed":
                _print_json(seed_business_templates(service.db, overwrite=args.overwrite))
            elif args.tpl_cmd == "create":
                _print_json(
                    service.db.upsert_template(
                        args.name,
                        args.body,
                        category=args.category,
                        default_media_path=args.media,
                    )
                )
            elif args.tpl_cmd == "list":
                _print_json(service.db.list_templates())
            return 0

        if args.command == "job":
            if args.job_cmd == "list":
                _print_json(service.db.list_jobs(status=args.status))
            elif args.job_cmd == "show":
                job = service.db.get_job(args.job_id)
                if not job:
                    raise ValidationError(f"Job id={args.job_id} not found.")
                job["items"] = service.db.get_dispatch_items(args.job_id)
                _print_json(job)
            elif args.job_cmd == "run":
                _print_json(service.run_job(args.job_id))
            elif args.job_cmd == "cancel":
                _print_json({"cancelled": service.db.cancel_job(args.job_id)})
            elif args.job_cmd == "export-csv":
                out = export_dispatch_report_csv(service.db, args.job_id, args.output_path)
                _print_json({"exported_to": str(out)})
            return 0

        if args.command == "metrics":
            _print_json(
                {
                    "metrics": service.db.get_metrics(),
                    "recent_logs": service.db.list_logs(limit=20),
                }
            )
            return 0

        if args.command == "analytics":
            _print_json(build_analytics_report(service.db, days=args.days))
            return 0

        if args.command == "demo-seed":
            _print_json(seed_demo_data(service))
            return 0

    except ValidationError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    finally:
        service.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
