from django.db import migrations


LEGACY_VERSION_TABLE = 'volume_volumeversion'
LEGACY_LIST_TABLE = 'volume_volumelist'


def _get_columns(connection, table):
    """返回表的字段名集合；表不存在时返回 None"""
    with connection.cursor() as cursor:
        if table not in connection.introspection.table_names(cursor):
            return None
        return {col.name for col in connection.introspection.get_table_description(cursor, table)}


def _col(columns, name, default_sql):
    """字段存在则取字段，否则用默认值占位（保证 SELECT 列结构一致）"""
    if columns and name in columns:
        return name
    return f'{default_sql} AS {name}'


def copy_legacy_volume_data(apps, schema_editor):
    """将旧表 VolumeVersion + VolumeList 的存量数据迁移到单表 Volume

    执行顺序：先复制数据，再由本迁移的 RunSQL 删除旧表。
    仅对仍存在旧表的历史库生效；全新环境无旧表，直接跳过（幂等，重复执行为空操作）。

    字段映射：
        VolumeVersion.project        -> Volume.project
        VolumeVersion.outline        -> Volume.outline（为空时回退到项目最新大纲）
        VolumeVersion.version_number -> Volume.version
        VolumeList.*                 -> Volume.volume_number/title/summary/content/chapter_count/is_locked
    """
    connection = schema_editor.connection
    vv_cols = _get_columns(connection, LEGACY_VERSION_TABLE)
    vl_cols = _get_columns(connection, LEGACY_LIST_TABLE)
    if not vv_cols or not vl_cols:
        # 旧表不存在（全新环境或已删表），无需迁移
        return

    required_vv = {'project_id', 'version_number'}
    required_vl = {'volume_version_id', 'volume_number'}
    if not required_vv.issubset(vv_cols) or not required_vl.issubset(vl_cols):
        # 旧表结构不符合预期，跳过以避免误写
        return

    where_parts = []
    if 'is_deleted' in vv_cols:
        where_parts.append('COALESCE(vv.is_deleted, false) = false')
    if 'is_deleted' in vl_cols:
        where_parts.append('COALESCE(vl.is_deleted, false) = false')
    where_sql = ('WHERE ' + ' AND '.join(where_parts)) if where_parts else ''

    select_sql = f'''
        SELECT
            vv.project_id AS project_id,
            {_col(vv_cols, 'outline_id', 'NULL')},
            vv.version_number AS version,
            vl.volume_number AS volume_number,
            {_col(vl_cols, 'title', "''")},
            {_col(vl_cols, 'summary', "''")},
            {_col(vl_cols, 'content', "''")},
            {_col(vl_cols, 'chapter_count', '0')},
            {_col(vl_cols, 'is_locked', 'false')}
        FROM {LEGACY_LIST_TABLE} vl
        JOIN {LEGACY_VERSION_TABLE} vv ON vl.volume_version_id = vv.id
        {where_sql}
    '''

    insert_sql = '''
        INSERT INTO volume
            (project_id, outline_id, version, volume_number, title,
             summary, content, chapter_count, is_locked, created_at, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
        ON CONFLICT (project_id, version, volume_number) DO NOTHING
    '''

    Outline = apps.get_model('outline', 'Outline')

    with connection.cursor() as cursor:
        cursor.execute(select_sql)
        rows = cursor.fetchall()

        latest_outline_cache = {}
        for row in rows:
            (project_id, outline_id, version, volume_number, title,
             summary, content, chapter_count, is_locked) = row

            # outline 在新模型中为必填：旧数据缺失时回退到项目最新大纲版本
            if outline_id is None:
                if project_id not in latest_outline_cache:
                    latest_outline_cache[project_id] = (
                        Outline.objects
                        .filter(project_id=project_id, is_deleted=False, version__gt=0)
                        .order_by('-version')
                        .values_list('id', flat=True)
                        .first()
                    )
                outline_id = latest_outline_cache[project_id]
            if outline_id is None:
                continue

            cursor.execute(insert_sql, [
                project_id, outline_id, version, volume_number, title,
                summary or '', content or '', chapter_count or 0, bool(is_locked),
            ])


def reverse_copy(apps, schema_editor):
    """回滚：不做任何操作（旧表已删除，无法还原）"""
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('volume', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(copy_legacy_volume_data, reverse_copy),
        migrations.RunSQL(
            sql="DROP TABLE IF EXISTS volume_volumelist CASCADE;",
            reverse_sql="-- reverse not supported",
        ),
        migrations.RunSQL(
            sql="DROP TABLE IF EXISTS volume_volumeversion CASCADE;",
            reverse_sql="-- reverse not supported",
        ),
    ]
