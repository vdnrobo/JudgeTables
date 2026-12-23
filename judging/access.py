def is_administrator(user):
    return user.is_authenticated and user.is_active and (user.is_staff or user.is_superuser)
