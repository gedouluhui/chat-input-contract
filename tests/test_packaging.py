from pathlib import Path
import tomllib
import unittest


class PackagingTests(unittest.TestCase):
    def test_capture_declares_template_runtime(self):
        metadata = tomllib.loads((Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text(encoding='utf-8'))
        capture = metadata['project']['optional-dependencies']['capture']
        self.assertIn('jinja2==3.1.6', capture)
        self.assertIn('transformers==5.8.0', capture)
        self.assertIn('tokenizers==0.22.2', capture)
        self.assertEqual(metadata['project']['dependencies'], [])

    def test_release_tags_run_ci(self):
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/ci.yml').read_text(encoding='utf-8')
        self.assertIn("branches: ['**']", workflow)
        self.assertIn("tags: ['v*']", workflow)

    def test_release_metadata_runtime_and_install_docs_match_current_version(self):
        root = Path(__file__).resolve().parents[1]
        project = tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))['project']
        version = project['version']
        import chat_input_contract
        self.assertEqual(chat_input_contract.__version__, version)
        self.assertEqual(project['urls']['Homepage'],
                         f'https://github.com/gedouluhui/chat-input-contract/releases/tag/v{version}')
        command = ('https://github.com/gedouluhui/chat-input-contract/'
                   f'releases/download/v{version}/chat_input_contract-{version}-py3-none-any.whl')
        for name in ('README.md', 'README.zh-CN.md'):
            with self.subTest(name=name):
                text = (root / name).read_text(encoding='utf-8')
                self.assertIn(command, text)
                self.assertIn('python -m pip install .', text)
                self.assertIn(f'python -m pip install "https://github.com/gedouluhui/chat-input-contract/releases/download/v{version}/', text)
        changelog = (root / 'CHANGELOG.md').read_text(encoding='utf-8')
        self.assertIn(f'## {version} ', changelog)
        self.assertIn('## Unreleased', changelog)


if __name__ == '__main__':
    unittest.main()
