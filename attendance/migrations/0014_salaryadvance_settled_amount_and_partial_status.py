from decimal import Decimal
from django.db import migrations, models


def backfill_settled_amounts(apps, schema_editor):
    SalaryAdvance = apps.get_model('attendance', 'SalaryAdvance')
    MonthlyPayroll = apps.get_model('attendance', 'MonthlyPayroll')

    settled_advs = list(
        SalaryAdvance.objects.filter(status='settled').order_by(
            'user_id', 'year', 'month', 'date_given', 'created_at', 'id'
        )
    )
    by_period = {}
    for adv in settled_advs:
        by_period.setdefault((adv.user_id, adv.year, adv.month), []).append(adv)

    for (user_id, year, month), adv_list in by_period.items():
        payroll = MonthlyPayroll.objects.filter(
            user_id=user_id, year=year, month=month, status='paid'
        ).first()
        total_adv = sum((a.amount for a in adv_list), Decimal('0.00'))
        if payroll is not None:
            available = max(Decimal('0.00'), payroll.net_salary or Decimal('0.00'))
            if available < total_adv:
                for adv in adv_list:
                    apply_amt = min(available, adv.amount)
                    adv.settled_amount = apply_amt.quantize(Decimal('0.01'))
                    available -= apply_amt
                    if adv.settled_amount >= adv.amount:
                        adv.settled_amount = adv.amount
                        adv.status = 'settled'
                    elif adv.settled_amount > Decimal('0.00'):
                        adv.status = 'partially_settled'
                    else:
                        adv.status = 'pending'
                        adv.settled_by_id = None
                        adv.settled_at = None
                    adv.save(update_fields=['settled_amount', 'status', 'settled_by', 'settled_at'])
                continue

        for adv in adv_list:
            adv.settled_amount = adv.amount
            adv.save(update_fields=['settled_amount'])


def reverse_backfill(apps, schema_editor):
    SalaryAdvance = apps.get_model('attendance', 'SalaryAdvance')
    SalaryAdvance.objects.filter(status='partially_settled').update(status='pending')


class Migration(migrations.Migration):

    dependencies = [
        ('attendance', '0013_attendanceauditlog_attendance__timesta_d0677e_idx_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='salaryadvance',
            name='settled_amount',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=10),
        ),
        migrations.AlterField(
            model_name='salaryadvance',
            name='status',
            field=models.CharField(
                choices=[
                    ('pending', 'Pending Settlement'),
                    ('partially_settled', 'Partially Settled'),
                    ('settled', 'Settled'),
                ],
                db_index=True,
                default='pending',
                max_length=20,
            ),
        ),
        migrations.RunPython(backfill_settled_amounts, reverse_backfill),
    ]
