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

from sqlalchemy import select, text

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
    sub.add_parser("backup", help="نسخة احتياطية من قاعدة البيانات").set_defaults(func=cmd_backup)

    restore = sub.add_parser("restore", help="استعادة نسخة احتياطية")
    restore.add_argument("file")
    restore.set_defaults(func=cmd_restore)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
