from .access import is_administrator
from django.conf import settings

def role(request):
    return {'is_administrator': is_administrator(request.user), 'site_name': settings.SITE_NAME}
