"""Permission anchors for councillor service requests.

The service-request data lives in Supabase; this model exists only so Django
can own the feature capability.
"""

from django.db import models


class ServiceRequestCapability(models.Model):
    """No table; exists only to own the service-request capability."""

    class Meta:
        managed = False
        default_permissions = ()
        permissions = [
            ('use_service_requests',
             'Can create and follow councillor service requests'),
        ]
        verbose_name = 'Service request capability'
        verbose_name_plural = 'Service request capabilities'
