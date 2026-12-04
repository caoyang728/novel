"""M2 —— GraphNode / GraphEdge 挂卷版本 + 节点唯一约束拆分"""
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('graph', '0004_alter_graphedge_edge_type'),
        ('volume', '0007_volume_version'),
    ]

    operations = [
        migrations.AddField(
            model_name='graphnode',
            name='volume_version',
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name='graph_nodes',
                to='volume.volumeversion',
                verbose_name='所属卷版本',
            ),
        ),
        migrations.AddField(
            model_name='graphedge',
            name='volume_version',
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name='graph_edges',
                to='volume.volumeversion',
                verbose_name='所属卷版本',
            ),
        ),
        migrations.RemoveConstraint(
            model_name='graphnode',
            name='unique_graph_node_per_project',
        ),
        migrations.AddConstraint(
            model_name='graphnode',
            constraint=models.UniqueConstraint(
                condition=models.Q(('volume_version__isnull', False)),
                fields=('volume_version', 'node_type', 'name'),
                name='uq_graph_node_version_type_name',
            ),
        ),
        migrations.AddConstraint(
            model_name='graphnode',
            constraint=models.UniqueConstraint(
                condition=models.Q(('volume_version__isnull', True)),
                fields=('project', 'node_type', 'name'),
                name='uq_graph_node_project_type_name_unbound',
            ),
        ),
    ]