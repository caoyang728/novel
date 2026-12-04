"""
chapter 模型测试

运行命令:
    docker compose exec django python manage.py test apps.chapter.tests.test_models --keepdb
"""
from apps.chapter.tests.base import _ChapterViewTestCase


class ChapterModelTest(_ChapterViewTestCase):
    """ChapterList 模型"""

    def test_str_contains_volume_and_chapter_title(self):
        self.assertEqual(str(self.chapter), '第1卷 - 第1章 第1章')
