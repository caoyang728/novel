# -*- coding: utf-8 -*-
"""
世界观字段改名：is_finalized → is_locked

保留原数据（RenameField），并统一用户可见语义为「锁定」。
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('worldview', '0009_fix_drop_stale_one2one_constraint'),
    ]

    operations = [
        migrations.RenameField(
            model_name='worldview',
            old_name='is_finalized',
            new_name='is_locked',
        ),
    ]
