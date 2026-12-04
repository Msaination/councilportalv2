"""Permission anchors for the complaints gateway.

The gateway reads and writes Supabase, so it owns no local table. Django still
needs a model to attach the capabilities that gate its endpoints.
"""

from django.db import models


class ComplaintCapability(models.Model):
    """No table; exists only to own the complaints capabilities."""

    class Meta:
        managed = False
        default_permissions = ()
        permissions = [
            ('view_complaints', 'Can view ward complaints'),
            ('escalate_complaints', 'Can escalate ward complaints'),
        ]
        verbose_name = 'Complaint capability'
        verbose_name_plural = 'Complaint capabilities'
