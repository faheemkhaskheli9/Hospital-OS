import gzip
import io
import os
from datetime import timedelta

from django.core import serializers
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from .models import AuditEvent, Hospital

# Below a year an archive run would remove events a hospital still asks about day to day.
MIN_RETENTION_DAYS = 365


def cutoff_for(days):
    if days < MIN_RETENTION_DAYS:
        raise ValueError(f"Retention must be at least {MIN_RETENTION_DAYS} days.")
    return timezone.now() - timedelta(days=days)


def archive_audit_events(path, days, actor=None):
    """Move audit events older than `days` to a new gzipped JSON-lines fixture at `path`, then delete them.
    Returns (cutoff, {hospital_id: count}); an empty dict means nothing was due and no file was made.
    Raises ValueError for a too-short retention and FileExistsError for an existing `path`."""
    cutoff = cutoff_for(days)
    old = AuditEvent.objects.filter(at__lt=cutoff)
    with transaction.atomic():
        per_hospital = dict(old.values_list("hospital").annotate(n=Count("pk")).order_by())
        total = sum(per_hospital.values())
        if not total:
            return cutoff, {}
        raw = open(path, "xb")
        try:
            with raw:
                with gzip.GzipFile(fileobj=raw, mode="wb") as gz, io.TextIOWrapper(gz, encoding="utf-8", newline="\n") as f:
                    serializers.serialize("jsonl", old.order_by("pk").iterator(chunk_size=2000), stream=f)
                raw.flush()
                os.fsync(raw.fileno())  # on disk before the rows are deleted
            # Queryset delete: the model's delete() guard is for app code; archiving is the one sanctioned removal.
            deleted, _ = old.delete()
            if deleted != total:
                raise RuntimeError(f"Wrote {total} events but {deleted} matched the delete; nothing was deleted.")
        except BaseException:
            os.remove(path)
            raise
        for hospital in Hospital.objects.filter(pk__in=per_hospital):
            AuditEvent.objects.create(hospital=hospital, actor=actor, action="audit.archive",
                                      object_type=hospital._meta.label_lower, object_id=str(hospital.pk))
    return cutoff, per_hospital
