"""Command line helpers: python -m app.cli <command>"""
from __future__ import annotations

import argparse
import datetime as dt
import getpass
import os
import shutil
import subprocess
import sys
from pathlib import Path

from sqlalchemy import or_, select, text

from .config import settings
from .db import SessionLocal, init_db
from .models import AuditLog, User
from .security import hash_password, password_problem


def cmd_init_db(args) -> None:
    init_db()
    print("تم إنشاء الجداول والفهارس.")


def cmd_seed(args) -> None:
    from .seed import run_seed

    init_db()
    with SessionLocal() as session:
        result = run_seed(session)
    print(f"تمت تهيئة البيانات الأساسية: {result}")


def cmd_create_admin(args) -> None:
    init_db()
    email = args.email or input("البريد الإلكتروني للمدير: ").strip()
    password = args.password or getpass.getpass("كلمة المرور: ")
    problem = password_problem(password)
    if problem:
        print(problem)
        sys.exit(1)
    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.email == email.lower()))
        if user:
            user.password_hash = hash_password(password)
            user.role = "super_admin"
            user.is_active = True
            user.email_verified = True
            print("تم تحديث حساب المدير الموجود.")
        else:
            user = User(
                email=email.lower(),
                full_name=args.name or "مدير النظام",
                password_hash=hash_password(password),
                role="super_admin",
                is_active=True,
                email_verified=True,
            )
            session.add(user)
            print("تم إنشاء حساب المدير.")
        session.add(AuditLog(actor_email=email, action="admin_bootstrap", detail="إنشاء/تحديث حساب المدير عبر سطر الأوامر"))
        session.commit()


def cmd_run_cycle(args) -> None:
    from .scheduler import scheduler

    stats = scheduler.run_once(trigger="cli")
    print(stats)


def cmd_reclassify(args) -> None:
    """Re-run classification over stored articles (after tuning keywords/rules)."""
    from sqlalchemy import select

    from .classifier import classify
    from .ingest.runner import active_keywords
    from .models import Article

    with SessionLocal() as session:
        keywords = active_keywords(session)
        rows = list(session.scalars(select(Article)))
        changed = 0
        for article in rows:
            result = classify(article.title, article.content_excerpt or "", keywords)
            before = (article.incident_type, article.importance)
            article.incident_type = result.incident_type
            article.importance = result.importance
            article.is_incident = result.is_incident
            article.importance_score = result.importance_score
            article.relevance_score = result.relevance
            article.confidence = result.confidence
            article.categories = [c["slug"] for c in result.categories]
            article.matched_keywords = result.matched_keywords
            article.governorate = result.governorate
            article.water_body = result.water_body
            if before != (article.incident_type, article.importance):
                changed += 1
        session.commit()
        print(f"أُعيد تصنيف {len(rows)} خبرًا، تغيّر {changed}.")


def cmd_backfill_dates(args) -> None:
    """Re-read every stored article's publication date from the publisher page."""
    from .ingest.http import PoliteFetcher
    from .ingest.pubdate import resolve_for_url
    from .models import Article

    init_db()
    fetcher = PoliteFetcher()
    done = updated = 0
    failed: dict[str, int] = {}
    sources: dict[str, int] = {}
    try:
        with SessionLocal() as session:
            stmt = select(Article).order_by(Article.published_at.desc().nullslast(), Article.id.desc())
            if not args.force:
                stmt = stmt.where(
                    or_(
                        Article.published_source.is_(None),
                        Article.published_source.notin_(("json-ld", "meta", "time-tag", "visible")),
                    )
                )
            if args.limit:
                stmt = stmt.limit(args.limit)
            rows = list(session.scalars(stmt))
            print(f"عدد الأخبار المطلوب فحصها: {len(rows)}")
            for index, article in enumerate(rows, 1):
                reference = article.feed_published_at or article.published_at
                info = resolve_for_url(fetcher, article.url, reference=reference)
                article.published_checked_at = dt.datetime.now(dt.timezone.utc)
                article.feed_published_at = article.feed_published_at or article.published_at
                if info.published_at:
                    before = article.published_at
                    article.published_at = info.published_at
                    article.published_source = info.source
                    article.published_raw = (info.raw_value or "")[:120]
                    sources[info.source] = sources.get(info.source, 0) + 1
                    if before is None or abs((info.published_at - before).total_seconds()) > 60:
                        updated += 1
                else:
                    article.published_source = "feed" if article.feed_published_at else "unavailable"
                    article.published_raw = (info.error or "")[:120]
                    host = (article.outlet_domain or "").replace("www.", "") or "غير معروف"
                    failed[host] = failed.get(host, 0) + 1
                done += 1
                if index % 10 == 0:
                    session.commit()
                    print(f"  {index}/{len(rows)} …")
            session.commit()
    finally:
        fetcher.close()
    print(f"تم فحص {done} خبرًا، تغيّر تاريخ {updated}.")
    print(f"مصادر التاريخ: {sources}")
    if failed:
        top = sorted(failed.items(), key=lambda item: -item[1])[:12]
        print(f"تعذّر قراءة صفحة الخبر في {sum(failed.values())} خبرًا ({len(failed)} نطاقًا): {top}")


def cmd_push_selftest(args) -> None:
    """Send one test push to the devices saved for one account.

    Checks that this process has the VAPID keys and can reach the push
    service, which is what the scheduled cycle needs for real alerts.
    """
    from .models import PushSubscription
    from .notifications import send_push_payload

    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.email == args.email.lower()))
        if user is None:
            raise SystemExit(f"لا يوجد حساب بهذا البريد: {args.email}")
        devices = list(session.scalars(select(PushSubscription).where(PushSubscription.user_id == user.id)))
        print(f"أجهزة مسجّلة لهذا الحساب: {len(devices)}")
        sent, removed = send_push_payload(
            session,
            user,
            {
                "title": "اختبار إرسال من الدورة المجدولة",
                "body": "لو الرسالة دي وصلت، يبقى إرسال التنبيهات من الدورة المجدولة شغال.",
                "url": "/notifications",
                "level": "normal",
            },
        )
        if removed:
            session.commit()
        print(f"sent={sent} removed={removed}")


def cmd_backup(args) -> None:
    path = backup_database()
    print(path)


def cmd_restore(args) -> None:
    restore_database(Path(args.file))


def backup_database() -> Path:
    """pg_dump the whole database into data/backups, keeping the newest N."""
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = settings.backups_dir / f"marsad-{stamp}.sql"
    url = settings.database_url.replace("postgresql+psycopg2://", "postgresql://")
    with target.open("wb") as fh:
        proc = subprocess.run(["pg_dump", "--no-owner", "--no-privileges", url], stdout=fh, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        target.unlink(missing_ok=True)
        raise RuntimeError(proc.stderr.decode("utf-8", "ignore")[:400])
    backups = sorted(settings.backups_dir.glob("marsad-*.sql"))
    for old in backups[: max(0, len(backups) - settings.backup_keep)]:
        old.unlink(missing_ok=True)
    return target


def restore_database(path: Path) -> None:
    if not path.exists():
        raise SystemExit(f"ملف غير موجود: {path}")
    url = settings.database_url.replace("postgresql+psycopg2://", "postgresql://")
    with path.open("rb") as fh:
        proc = subprocess.run(["psql", url], stdin=fh, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise SystemExit(proc.stderr.decode("utf-8", "ignore")[:400])
    print(f"تمت الاستعادة من {path}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="منظومة الرصد البيئي والنهري")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="إنشاء الجداول والفهارس").set_defaults(func=cmd_init_db)
    sub.add_parser("seed", help="تهيئة الكلمات المفتاحية والمصادر").set_defaults(func=cmd_seed)

    admin = sub.add_parser("create-admin", help="إنشاء حساب مدير النظام")
    admin.add_argument("--email")
    admin.add_argument("--password")
    admin.add_argument("--name")
    admin.set_defaults(func=cmd_create_admin)

    sub.add_parser("run-cycle", help="تشغيل دورة رصد واحدة الآن").set_defaults(func=cmd_run_cycle)
    sub.add_parser("reclassify", help="إعادة تصنيف الأخبار المخزنة بعد تعديل القواعد").set_defaults(func=cmd_reclassify)
    backfill = sub.add_parser("backfill-dates", help="إعادة قراءة تاريخ النشر من صفحة كل خبر")
    backfill.add_argument("--limit", type=int, default=0)
    backfill.add_argument("--force", action="store_true")
    backfill.set_defaults(func=cmd_backfill_dates)

    selftest = sub.add_parser("push-selftest", help="إرسال إشعار تجريبي لأجهزة حساب واحد")
    selftest.add_argument("--email", required=True)
    selftest.set_defaults(func=cmd_push_selftest)

    sub.add_parser("backup", help="نسخة احتياطية من قاعدة البيانات").set_defaults(func=cmd_backup)

    restore = sub.add_parser("restore", help="استعادة نسخة احتياطية")
    restore.add_argument("file")
    restore.set_defaults(func=cmd_restore)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
