from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("apps.core.urls")),
    path("api/", include("apps.portfolio.urls")),
    path("api/", include("apps.contact.urls")),
    path("api/", include("apps.blog.urls")),
    path("api/dashboard/planner/", include("apps.planner.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
