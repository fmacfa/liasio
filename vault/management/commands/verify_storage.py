"""Verify a restored vault, including trash, staged blocks and encrypted records."""

import hashlib
import json
from collections import Counter

from cryptography.fernet import InvalidToken
from django.core.management.base import BaseCommand, CommandError
from django.db.models import F

from vault.mfa import cipher
from vault.models import (
    APIReceipt,
    Asset,
    Collection,
    ShareLink,
    UploadSession,
    User,
    Webhook,
)
from vault.resumable import part_path


class Command(BaseCommand):
    help = (
        "Verify hashes, quota counters, staged uploads, MFA, webhooks and API receipts."
    )

    def handle(self, *args, **options):
        count = users = 0
        stored, reserved = Counter(), Counter()
        errors = []
        key = cipher()

        def verify_encrypted(value, record):
            try:
                key.decrypt(value.encode())
            except (InvalidToken, ValueError):
                errors.append(
                    f"Cannot decrypt {record}. Restore the original encryption key."
                )

        assets = (
            Asset.all_objects.order_by()
            .only("blob", "size", "sha256")
            .annotate(owner_id=F("collection__owner_id"))
        )
        for asset in assets.iterator():
            try:
                with asset.blob.open("rb") as source:
                    digest = hashlib.file_digest(source, "sha256").hexdigest()
                if digest != asset.sha256 or asset.blob.size != asset.size:
                    errors.append(f"Integrity mismatch for asset {asset.pk}")
            except OSError:
                errors.append(f"Missing asset {asset.pk}")
            count += 1
            stored[asset.owner_id] += asset.size
        pending = UploadSession.objects.filter(state="pending").prefetch_related(
            "parts"
        )
        for session in pending.iterator(chunk_size=100):
            reserved[session.owner_id] += session.size
            parts = session.parts.all()
            if not parts or sum(part.size for part in parts) != session.size:
                errors.append(f"Manifest size mismatch for upload {session.pk}")
            for part in parts:
                path = part_path(part)
                if part.offset > part.size:
                    errors.append(f"Invalid staged offset for part {part.pk}")
                elif part.offset and (
                    not path.is_file() or path.stat().st_size < part.offset
                ):
                    errors.append(f"Missing staged bytes for part {part.pk}")
        for user in User.objects.only(
            "used_bytes", "reserved_bytes", "mfa_secret"
        ).iterator():
            users += 1
            if (stored[user.pk], reserved[user.pk]) != (
                user.used_bytes,
                user.reserved_bytes,
            ):
                errors.append(f"Quota counter mismatch for account {user.pk}")
            if user.mfa_secret:
                verify_encrypted(user.mfa_secret, f"MFA for account {user.pk}")
        for hook in Webhook.objects.only("destination", "secret").iterator():
            verify_encrypted(hook.destination, f"destination for webhook {hook.pk}")
            verify_encrypted(hook.secret, f"secret for webhook {hook.pk}")
        for receipt in APIReceipt.objects.only("response").iterator(chunk_size=20):
            verify_encrypted(receipt.response, f"API receipt {receipt.pk}")
        if errors:
            raise CommandError("\n".join(errors))
        self.stdout.write(
            json.dumps(
                {
                    "verified": True,
                    "files": count,
                    "bytes": stored.total(),
                    "users": users,
                    "collections": Collection.all_objects.count(),
                    "links": ShareLink.objects.count(),
                }
            )
        )
