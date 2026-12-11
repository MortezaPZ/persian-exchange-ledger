from django.db import models


class NetWorthSnapshot(models.Model):
    """تراز دارایی صرافی در پایان یک روز — برای مورد کارفرما: «قبل از پایان روز
    تراز بگیرد و آرشیو کند تا سابقه قبلی‌ها را داشته باشم».

    هر روز یک رکورد دارد؛ محتوای آن همان خروجی
    ``ledger.balances.net_worth_snapshot(as_of=...)`` است که برای آرشیو به
    JSON قابل‌سریال تبدیل شده.
    """

    date = models.DateField(unique=True)
    grand_total = models.DecimalField(max_digits=20, decimal_places=2)
    rows = models.JSONField(default=list)
    is_automatic = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date"]

    def __str__(self):
        return f"تراز {self.date}"
