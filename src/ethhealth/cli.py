"""Command line: ``ethhealth ingest {dhis2,emr}`` and ``ethhealth runs``."""

from __future__ import annotations

import argparse
import sys

from ethhealth.config import get_settings, get_sources
from ethhealth.ingestion.bronze import BronzeWriter


def _dhis2_client():
    from ethhealth.ingestion.dhis2.client import Dhis2Client

    s = get_settings()
    return Dhis2Client(
        s.dhis2_base_url,
        pat=s.dhis2_pat.get_secret_value() if s.dhis2_pat else None,
        username=s.dhis2_username,
        password=s.dhis2_password.get_secret_value() if s.dhis2_password else None,
    )


def _emr_engine():
    from sqlalchemy import create_engine

    s = get_settings()
    if not s.emr_dsn:
        sys.exit("ETHHEALTH_EMR_DSN is not set")
    return create_engine(s.emr_dsn.get_secret_value(), pool_pre_ping=True)


def cmd_ingest(args: argparse.Namespace) -> None:
    writer = BronzeWriter(get_settings())
    sources = get_sources()
    if args.source == "dhis2":
        from ethhealth.ingestion.dhis2 import pipeline

        if not sources.dhis2:
            sys.exit("no dhis2 source in sources.yaml")
        with _dhis2_client() as client:
            for resource in sources.dhis2.metadata:
                pipeline.ingest_metadata(client, writer, sources.dhis2, resource)
            pipeline.ingest_data_values(client, writer, sources.dhis2)
    elif args.source == "weather":
        from ethhealth.orchestration.tasks import run_weather

        print(run_weather())
    else:
        from ethhealth.ingestion.emr import pipeline

        if not sources.emr:
            sys.exit("no emr source in sources.yaml")
        pipeline.ingest_all(_emr_engine(), writer, sources.emr)


def cmd_runs(args: argparse.Namespace) -> None:
    runs = BronzeWriter(get_settings()).runs().to_pylist()
    runs.sort(key=lambda r: r["started_at"], reverse=True)
    print(f"{'started (UTC)':20} {'source':16} {'entity':22} {'status':8} {'recv':>8} {'new':>8}")
    for r in runs[: args.limit]:
        print(
            f"{r['started_at']:%Y-%m-%d %H:%M:%S}  {r['source_system']:16} {r['source_entity']:22} "
            f"{r['status']:8} {r['rows_received']:>8} {r['rows_inserted']:>8}"
        )


def _silver():
    from ethhealth.silver.catalog import Silver

    return Silver(get_settings(), get_sources())


def cmd_silver(args: argparse.Namespace) -> None:
    silver = _silver()
    if args.model == "list":
        for name, m in silver.models.items():
            outs = ", ".join(f"{o.zone}/{m.system}/{o.name}" for o in m.outputs)
            print(f"{name:34} {m.description}\n{'':34} -> {outs}")
        return
    names = list(silver.models) if args.model == "all" else [args.model]
    for name in names:
        r = silver.run(name, full_refresh=args.full_refresh)
        print(
            f"{name:34} read={r.rows_read:<8} quarantined={r.rows_quarantined:<6} "
            f"written={r.rows_written}"
        )
    if args.model == "all" and get_sources().emr:
        print(f"{'mpi':34} {silver.run_mpi()}")


def cmd_mpi(args: argparse.Namespace) -> None:
    print(_silver().run_mpi())


def cmd_dq(args: argparse.Namespace) -> None:
    """Data-quality report: each model's latest run, rules with failures."""
    engine = _silver().engine
    dq = engine.read(engine.dq_uri)
    if dq is None:
        print("no Silver runs yet")
        return
    rows = dq.to_pylist()
    latest: dict[str, object] = {}
    for r in rows:
        if r["model"] not in latest or r["evaluated_at"] > latest[r["model"]]:
            latest[r["model"]] = r["evaluated_at"]
    print(f"{'model':34} {'rule':28} {'severity':8} {'failed':>8} {'checked':>8} {'rate':>7}")
    for r in sorted(rows, key=lambda r: (r["model"], r["severity"], -r["failed"])):
        if r["evaluated_at"] != latest[r["model"]] or (r["failed"] == 0 and not args.all):
            continue
        rate = r["failed"] / r["checked"] if r["checked"] else 0
        print(
            f"{r['model']:34} {r['rule']:28} {r['severity']:8} {r['failed']:>8} "
            f"{r['checked']:>8} {rate:>7.1%}"
        )


def cmd_gold(args: argparse.Namespace) -> None:
    from ethhealth.gold.catalog import Gold

    gold = Gold(get_settings(), get_sources())
    if args.models == ["list"]:
        for m in gold.models.values():
            print(f"{m.name:24} {m.group:8} {m.description}")
        return
    names = None if args.models == ["all"] else args.models
    for r in gold.run(names, publish=not args.no_publish):
        extra = f"  ({r.detail})" if r.detail else ""
        print(f"{r.model:24} {r.status:8} rows={r.rows:<8} published={r.published}{extra}")


def cmd_init_serving(args: argparse.Namespace) -> None:
    from ethhealth.gold.serving import init_serving

    print(init_serving(get_settings()))


def _writer_conn():
    import psycopg

    from ethhealth.gold.serving import libpq_dsn

    s = get_settings()
    if not s.serving_dsn:
        sys.exit("ETHHEALTH_SERVING_DSN is not set")
    return psycopg.connect(libpq_dsn(s.serving_dsn.get_secret_value()))


def cmd_api_key(args: argparse.Namespace) -> None:
    import secrets

    from ethhealth.api.app import hash_key

    with _writer_conn() as conn:
        if args.action == "create":
            key = "eth_" + secrets.token_urlsafe(32)
            conn.execute(
                "INSERT INTO api.partners (partner_id, name, key_hash) VALUES (%s, %s, %s)"
                " ON CONFLICT (partner_id) DO UPDATE SET name = EXCLUDED.name,"
                " key_hash = EXCLUDED.key_hash, active = true, revoked_at = NULL",
                (args.partner, args.name or args.partner, hash_key(key)),
            )
            print(f"API key for {args.partner} (shown once; any earlier key is replaced):\n{key}")
        elif args.action == "revoke":
            n = conn.execute(
                "UPDATE api.partners SET active = false, revoked_at = now() WHERE partner_id = %s",
                (args.partner,),
            ).rowcount
            print(f"revoked {args.partner}" if n else f"no partner {args.partner}")
        else:
            rows = conn.execute(
                "SELECT p.partner_id, p.name, p.active, p.created_at, count(l.id), max(l.at)"
                " FROM api.partners p LEFT JOIN api.request_log l USING (partner_id)"
                " GROUP BY 1, 2, 3, 4 ORDER BY 1"
            ).fetchall()
            print(f"{'partner':20} {'name':30} {'active':6} {'requests':>8}  last request")
            for pid, name, active, _created, n, last in rows:
                print(f"{pid:20} {name:30} {active!s:6} {n:>8}  {last or '-'}")


def cmd_ml(args: argparse.Namespace) -> None:
    from ethhealth.advanced.pipeline import run_ml

    print(run_ml(get_settings(), force_retrain=args.retrain, publish=not args.no_publish))


def cmd_init_storage(args: argparse.Namespace) -> None:
    from ethhealth.storage import init_storage

    print(f"bucket ready: {init_storage(get_settings())}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="ethhealth")
    sub = parser.add_subparsers(dest="command", required=True)
    p_ingest = sub.add_parser("ingest", help="land a source in Bronze")
    p_ingest.add_argument("source", choices=["dhis2", "emr", "weather"])
    p_ingest.set_defaults(func=cmd_ingest)
    p_runs = sub.add_parser("runs", help="recent ingestion runs")
    p_runs.add_argument("--limit", type=int, default=20)
    p_runs.set_defaults(func=cmd_runs)
    p_silver = sub.add_parser("silver", help="run Silver models: <model>, all, or list")
    p_silver.add_argument("model")
    p_silver.add_argument("--full-refresh", action="store_true", help="rebuild from all Bronze")
    p_silver.set_defaults(func=cmd_silver)
    sub.add_parser("mpi", help="rebuild the Master Patient Index").set_defaults(func=cmd_mpi)
    p_dq = sub.add_parser("dq", help="data-quality report for each model's latest run")
    p_dq.add_argument("--all", action="store_true", help="include rules with no failures")
    p_dq.set_defaults(func=cmd_dq)
    p_gold = sub.add_parser("gold", help="build Gold tables: <model ...>, all, or list")
    p_gold.add_argument("models", nargs="+")
    p_gold.add_argument("--no-publish", action="store_true", help="don't copy to Postgres")
    p_gold.set_defaults(func=cmd_gold)
    sub.add_parser(
        "init-serving", help="create the analytics DB, roles and gold schema"
    ).set_defaults(func=cmd_init_serving)
    p_key = sub.add_parser("api-key", help="partner API keys: create, revoke, list")
    p_key.add_argument("action", choices=["create", "revoke", "list"])
    p_key.add_argument("partner", nargs="?", help="partner id, e.g. ephi or who-ethiopia")
    p_key.add_argument("--name", help="partner's display name")
    p_key.set_defaults(func=cmd_api_key)
    p_ml = sub.add_parser("ml", help="build features, forecast, publish")
    p_ml.add_argument("--retrain", action="store_true", help="ignore the registered model")
    p_ml.add_argument("--no-publish", action="store_true")
    p_ml.set_defaults(func=cmd_ml)
    p_init = sub.add_parser("init-storage", help="create the lake bucket and enable versioning")
    p_init.set_defaults(func=cmd_init_storage)
    args = parser.parse_args(argv)
    if getattr(args, "action", None) in ("create", "revoke") and not args.partner:
        parser.error(f"api-key {args.action} needs a partner id")
    args.func(args)


if __name__ == "__main__":
    main()
