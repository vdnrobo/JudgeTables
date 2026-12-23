from django.contrib.auth import views as auth_views
from django.urls import include, path
from judging.code_login import code_login

urlpatterns = [
    path('login/', code_login, name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('', include('judging.urls')),
]
