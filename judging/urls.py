from django.urls import path
from . import views
from . import tool_views, archive_views

urlpatterns = [
    path('tools/', tool_views.tools, name='tools'),
    path('tools/people/', tool_views.directory, name='directory'),
    path('tools/people/suggest/', tool_views.suggest_people, name='suggest_people'),
    path('tools/export/', archive_views.backup_export, name='backup_export'),
    path('tools/restore/', archive_views.backup_restore, name='backup_restore'),
    path('tools/summaries/new/', tool_views.summary_edit, name='summary_create'),
    path('tools/summaries/<uuid:summary_id>/', tool_views.summary_manage, name='summary_manage'),
    path('tools/summaries/<uuid:summary_id>/edit/', tool_views.summary_edit, name='summary_edit'),
    path('tools/summaries/<uuid:summary_id>/publish/', tool_views.summary_publish, name='summary_publish'),
    path('summaries/<uuid:summary_id>/', tool_views.summary_detail, name='summary_detail'),
    path('', views.home, name='home'),
    path('competitions/new/', views.competition_edit, name='competition_create'),
    path('competitions/<int:pk>/', views.competition_detail, name='competition_detail'),
    path('competitions/<int:pk>/regulation/', views.regulation, name='regulation'),
    path('competitions/<int:pk>/edit/', views.competition_edit, name='competition_edit'),
    path('competitions/<int:pk>/delete/', views.competition_delete, name='competition_delete'),
    path('competitions/<int:pk>/participants/<int:participant_id>/', views.participant_action, name='participant_action'),
    path('competitions/<int:pk>/participants/<int:participant_id>/delete/', views.participant_delete, name='participant_delete'),
    path('competitions/<int:pk>/scoreboard/', views.scoreboard, name='scoreboard'),
    path('competitions/<int:pk>/attempts/<int:attempt_id>/', views.attempt_save, name='attempt_save'),
    path('competitions/<int:pk>/publish/', views.publish, name='publish'),
]
