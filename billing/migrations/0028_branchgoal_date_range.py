import calendar
import datetime
from django.db import migrations, models


def backfill_goal_dates(apps, schema_editor):
    BranchGoal = apps.get_model('billing', 'BranchGoal')
    today = datetime.date.today()
    for goal in BranchGoal.objects.all():
        base_date = goal.month or today
        start_d = base_date.replace(day=1)
        last_day = calendar.monthrange(start_d.year, start_d.month)[1]
        end_d = datetime.date(start_d.year, start_d.month, last_day)
        goal.start_date = start_d
        goal.end_date = end_d
        goal.save(update_fields=['start_date', 'end_date'])


def reverse_backfill_goal_dates(apps, schema_editor):
    BranchGoal = apps.get_model('billing', 'BranchGoal')
    for goal in BranchGoal.objects.all():
        if goal.start_date and not goal.month:
            goal.month = goal.start_date.replace(day=1)
            goal.save(update_fields=['month'])


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0027_bill_billing_bil_branch__5ff932_idx_and_more'),
    ]

    operations = [
        migrations.AlterUniqueTogether(
            name='branchgoal',
            unique_together=set(),
        ),
        migrations.AlterField(
            model_name='branchgoal',
            name='month',
            field=models.DateField(blank=True, help_text='First day of the start_date month (legacy/reference)', null=True),
        ),
        migrations.AddField(
            model_name='branchgoal',
            name='start_date',
            field=models.DateField(db_index=True, help_text='Goal start date (From Date)', null=True),
        ),
        migrations.AddField(
            model_name='branchgoal',
            name='end_date',
            field=models.DateField(db_index=True, help_text='Goal end date (To Date)', null=True),
        ),
        migrations.RunPython(backfill_goal_dates, reverse_backfill_goal_dates),
        migrations.AlterField(
            model_name='branchgoal',
            name='start_date',
            field=models.DateField(db_index=True, help_text='Goal start date (From Date)'),
        ),
        migrations.AlterField(
            model_name='branchgoal',
            name='end_date',
            field=models.DateField(db_index=True, help_text='Goal end date (To Date)'),
        ),
        migrations.AlterModelOptions(
            name='branchgoal',
            options={'ordering': ['-start_date', '-updated_at']},
        ),
        migrations.AddIndex(
            model_name='branchgoal',
            index=models.Index(fields=['branch', 'start_date', 'end_date'], name='billing_goal_branch_dates_idx'),
        ),
    ]
