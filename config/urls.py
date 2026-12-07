from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('mdt.urls')),
]

# NOTE: MEDIA_URL is deliberately NOT served publicly via static() — it is served
# through mdt.views.protected_media_view with @login_required and path checks.
if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
