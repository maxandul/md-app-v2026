"""The app keeps the newest backups only: each one is a full copy, and one is made before every mass step."""
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_return_rule_pages import PageFixture
from webapp.services import operations
from webapp.services.operations import backup_keep, create_system_backup, prune_backups


class PruneTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def backup(self, name, age_minutes):
        path = self.root / name
        path.write_bytes(b'x')
        stamp = time.time() - age_minutes * 60
        os.utime(path, (stamp, stamp))
        return path

    def names(self):
        return sorted(path.name for path in self.root.iterdir())

    def test_the_newest_stay_and_older_ones_go(self):
        for age in range(6):
            self.backup(f'MD_Backup_{age}.zip', age)
        self.assertEqual(prune_backups(self.root, 4), 2)
        self.assertEqual(self.names(), [f'MD_Backup_{age}.zip' for age in range(4)])
        # Nothing more to remove.
        self.assertEqual(prune_backups(self.root, 4), 0)

    def test_only_backups_of_the_app_are_touched(self):
        for age in range(5):
            self.backup(f'MD_Backup_{age}.zip', age)
        others = [self.backup('Restore_Upload_abc.zip', 99), self.backup('Notiz.txt', 99)]
        (self.root / 'MD_Backup_Ordner.zip').mkdir()
        prune_backups(self.root, 3)
        for path in others:
            self.assertTrue(path.is_file())
        self.assertTrue((self.root / 'MD_Backup_Ordner.zip').is_dir())
        self.assertEqual(len(list(self.root.glob('MD_Backup_?.zip'))), 3)

    def test_a_protected_backup_stays_whatever_its_age(self):
        for age in range(5):
            self.backup(f'MD_Backup_{age}.zip', age)
        prune_backups(self.root, 3, protect=('MD_Backup_4.zip',))
        self.assertIn('MD_Backup_4.zip', self.names())
        self.assertNotIn('MD_Backup_3.zip', self.names())

    def test_never_fewer_than_the_minimum(self):
        for age in range(6):
            self.backup(f'MD_Backup_{age}.zip', age)
        self.assertEqual(prune_backups(self.root, 0), 6 - operations.MIN_BACKUP_KEEP)

    def test_a_file_that_cannot_be_removed_stays_and_the_rest_goes_on(self):
        for age in range(6):
            self.backup(f'MD_Backup_{age}.zip', age)
        real = Path.unlink

        def unlink(path, *args, **kwargs):
            if path.name == 'MD_Backup_4.zip':
                raise PermissionError('in use')
            return real(path, *args, **kwargs)
        with patch.object(Path, 'unlink', unlink):
            self.assertEqual(prune_backups(self.root, 3), 2)
        self.assertIn('MD_Backup_4.zip', self.names())

    def test_a_missing_folder_is_no_error(self):
        self.assertEqual(prune_backups(self.root / 'fehlt', 3), 0)

    def test_setting(self):
        for value, expected in (('', operations.DEFAULT_BACKUP_KEEP), (None, operations.DEFAULT_BACKUP_KEEP),
                                ('abc', operations.DEFAULT_BACKUP_KEEP), ('12', 12), (50, 50),
                                ('1', operations.MIN_BACKUP_KEEP), (-4, operations.MIN_BACKUP_KEEP)):
            with self.subTest(value=value):
                self.assertEqual(backup_keep(value), expected)


class AppTest(PageFixture, unittest.TestCase):
    def make(self, keep=None):
        config = self.app.config
        return create_system_backup(self.db, database_path=Path(config['DATABASE']),
                                    storage_root=Path(config['STORAGE_ROOT']),
                                    dossier_root=Path(config['DOSSIER_HANDOFF_ROOT']),
                                    backup_root=Path(config['BACKUP_ROOT']), keep=keep)

    def made(self, count):
        """``count`` backups, each a minute older than the next; their names, oldest first.

        The time of the file is set by hand: backups written within one second differ only
        in the random part of their name, which says nothing about their order.
        """
        names = [self.make()['filename'] for _ in range(count)]
        root = Path(self.app.config['BACKUP_ROOT'])
        for index, name in enumerate(names):
            stamp = time.time() - (count - index) * 60
            os.utime(root / name, (stamp, stamp))
        return names

    def test_default_of_the_app(self):
        self.assertEqual(self.app.config['BACKUP_KEEP'], operations.DEFAULT_BACKUP_KEEP)

    def test_without_keep_nothing_is_removed(self):
        for _ in range(5):
            self.make()
        self.assertEqual(len(self.backups()), 5)

    def test_a_new_backup_removes_the_oldest_and_never_itself(self):
        older = self.made(4)
        result = self.make(keep=3)
        self.assertEqual(result['removed'], 2)
        # The new one and the two newest before it stay; the two oldest are gone.
        self.assertEqual(sorted(path.name for path in self.backups()), sorted([*older[2:], result['filename']]))

    def test_takeover_of_returns_keeps_the_newest_only(self):
        self.app.config['BACKUP_KEEP'] = 3
        older = self.made(4)
        self.stage('review')
        from webapp.services import return_decisions as decisions
        decisions.set_mode(self.db, 'propose')
        html = self.post('/ruecklaeufe/regeln/uebernehmen').get_data(as_text=True)
        self.assertIn('1 übernommen.', html)
        # The backup of the run itself and the two newest before it.
        run = self.db.execute('SELECT backup FROM hr_return_rule_runs ORDER BY id DESC LIMIT 1').fetchone()[0]
        self.assertEqual(sorted(path.name for path in self.backups()), sorted([*older[2:], run]))

    def test_administration_names_the_rule(self):
        self.make()
        html = self.page('/administration')
        self.assertIn('Die App behält die neusten 30 Sicherungen und löscht ältere, sobald eine neue entsteht.', html)


if __name__ == '__main__':
    unittest.main()
