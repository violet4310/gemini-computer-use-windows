"""Offline CLI regression checks. No desktop access or requests to Gemini."""
from pathlib import Path
import subprocess
import unittest
from tempfile import TemporaryDirectory

binary = Path(__file__).resolve().parent / 'gsa'


def run(*args, stdin=''):
    return subprocess.run([binary, '--dry-run', *args], input=stdin, text=True,
                          capture_output=True, timeout=5)


class CLI(unittest.TestCase):
    def test_standard_input(self):
        result = run('--new', '--mode', '氦', '--timeout', '0', '-', stdin='测试🙂\r\n第二行\n')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '测试🙂\n第二行\n')

    def test_literal(self):
        self.assertEqual(run('--', '--hello').stdout, '--hello\n')

    def test_files(self):
        with TemporaryDirectory() as temp:
            a, b = Path(temp)/'a b.txt', Path(temp)/'中文.txt'
            a.write_text('一', encoding='utf-8')
            b.write_text('two', encoding='utf-8')
            out = run('--file', a, '--file', b, '题')
            self.assertEqual(out.stdout, '题\n\n===== 文件 a b.txt =====\n一\n\n===== 文件 中文.txt =====\ntwo\n')
            # 非文本或过长的文件只传真实路径，不内联
            for binary_data in [b'\xff', b'\x00', b'a'*300001]:
                b.write_bytes(binary_data)
                out = run('--file', a, '--file', b, '题')
                self.assertEqual(out.returncode, 0)
                self.assertIn('===== 文件 a b.txt =====\n一', out.stdout)
                self.assertTrue(out.stdout.endswith(f'\n{b.resolve()}\n'), out.stdout[-200:])
                for flag in ['--chat', '--temporary']:
                    self.assertEqual(run(flag, '--file', b, '题').returncode, 2)
            self.assertEqual(run('--file', temp, '题').returncode, 2)
            self.assertEqual(run('--file', a.with_name('none'), '题').returncode, 2)

    def test_folder_path(self):
        with TemporaryDirectory() as temp:
            out = run('--task', temp, '题')
            self.assertEqual(out.stdout, f'题\n\n工作文件夹：\n{Path(temp).resolve()}\n')
            self.assertEqual(run('--task', 'Desktop', '题').stdout, '题\n')

    def test_remote(self):
        out = run('--ssh', 'me@example.com:~/a b', '题').stdout
        self.assertTrue(out.startswith('题\n\n远程机器：me@example.com\n远程工作文件夹：~/a b\n'))
        self.assertIn("-o BatchMode=yes me@example.com 'cd ", out)
        self.assertNotIn('远程工作文件夹', run('--resume', 'c_1a', '--ssh', 'host', '题').stdout)

    def test_resume(self):
        self.assertEqual(run('--resume', 'c_1a', '题').stdout, '题\n')
        with TemporaryDirectory() as temp:
            out = run('--resume', 'c_1a', '--task', temp, '题')
            self.assertTrue(out.stdout.endswith(f'{Path(temp).resolve()}\n'))

    def test_reject(self):
        for args in [[], ['-'], [' '], ['--mode'], ['--task','--new','q'],
                     ['--timeout','nan','q'], ['--timeout','-1','q'], ['--timeout','inf','q'],
                     ['--cleanup','q'], ['--delete-chat','标题'], ['--delete-chat','c_1','q'],
                     ['--chats','--modes'], ['--chats','q'], ['--modes','q'],
                     ['--temporary','--task','Desktop','q'],
                     ['--chat','--task','Desktop','q'], ['--chat','--temporary','q'],
                     ['--deny','q'], ['--always','--allow'], ['--choose'], ['--choose','A','q'], ['--choose','A','--deny'], ['--always','--deny'], ['--always','--modes'], ['--resume','标题','q'], ['--resume','c_1','--new','q'], ['--resume','c_1','--chat','q'],
                     ['--resume','c_1','--cleanup','q'], ['--resume','c_1','--chats'], ['--resume','c_1','--task','Desktop','q'], ['--allow','--deny'], ['--allow','--modes'], ['--task','./none','q'], ['--ssh','q'], ['--ssh','-x','q'], ['--ssh','a;b','q'], ['--ssh','host','--chat','q'], ['--ssh','host','--temporary','q'], ['--ssh','host','--modes'], ['--new','x','y']]:
            with self.subTest(args=args):
                result = run(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, '')


if __name__ == '__main__':
    unittest.main()
