"""
URL configuration for council_portal project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.admin.views.decorators import staff_member_required
from django.urls import include, path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)

admin.site.site_header = 'ECoP Admin'
admin.site.site_title = 'ECoP Admin'
admin.site.index_title = 'ECoP — Emalahleni Council Portal'

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/', include('accounts.urls')),
    path('api/', include('documents.urls')),
    path('api/', include('calendar_app.urls')),
    path('api/', include('complaints.urls')),
    path('api/', include('service_requests.urls')),
    # Staff-only API docs; keep internal endpoints out of public reach.
    path(
        'api/schema/',
        staff_member_required(SpectacularAPIView.as_view()),
        name='api-schema',
    ),
    path(
        'api/docs/',
        staff_member_required(
            SpectacularSwaggerView.as_view(url_name='api-schema')
        ),
        name='api-docs',
    ),
    path(
        'api/redoc/',
        staff_member_required(
            SpectacularRedocView.as_view(url_name='api-schema')
        ),
        name='api-redoc',
    ),
]

# Serve media files in development
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
