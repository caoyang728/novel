"""M2 —— TimelineEvent 挂卷版本"""
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('timeline', '0002_timelineevent_chapter_timelineevent_characters_and_more'),
        ('volume', '0007_volume_version'),
    ]

    operations = [
        migrations.AddField(
            model_name='timelineevent',
            name='volume_version',
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name='timeline_events',
                to='volume.volumeversion',
                verbose_name='所属卷版本',
            ),
        ),
    ]