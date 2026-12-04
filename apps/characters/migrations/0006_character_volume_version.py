"""M2 —— Character / CharacterTrajectory 挂卷版本 + 唯一约束拆分"""
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('characters', '0005_alter_charactertrajectory_options_and_more'),
        ('volume', '0007_volume_version'),
    ]

    operations = [
        migrations.AddField(
            model_name='character',
            name='volume_version',
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name='characters',
                to='volume.volumeversion',
                verbose_name='所属卷版本',
            ),
        ),
        migrations.AddField(
            model_name='charactertrajectory',
            name='volume_version',
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name='character_trajectories',
                to='volume.volumeversion',
                verbose_name='所属卷版本',
            ),
        ),
        migrations.RemoveConstraint(
            model_name='character',
            name='unique_character_name_per_project',
        ),
        migrations.AddConstraint(
            model_name='character',
            constraint=models.UniqueConstraint(
                condition=models.Q(('volume_version__isnull', False)),
                fields=('volume_version', 'name'),
                name='uq_character_version_name',
            ),
        ),
        migrations.AddConstraint(
            model_name='character',
            constraint=models.UniqueConstraint(
                condition=models.Q(('volume_version__isnull', True)),
                fields=('project', 'name'),
                name='uq_character_project_name_unbound',
            ),
        ),
    ]