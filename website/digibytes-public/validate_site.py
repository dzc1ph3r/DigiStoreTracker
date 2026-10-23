"""Check the complete static artifact and its local navigation before publication."""

from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent / 'dist'


class Document(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.assets = []
        self.ids = set()
        self.h1_count = 0
        self.has_description = False

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        if tag == 'a' and attributes.get('href'):
            self.links.append(attributes['href'])
        if tag in ('img', 'script') and attributes.get('src'):
            self.assets.append(attributes['src'])
        if tag == 'link' and attributes.get('href'):
            self.assets.append(attributes['href'])
        if 'id' in attributes:
            self.ids.add(attributes['id'])
        self.h1_count += tag == 'h1'
        if tag == 'meta' and attributes.get('name') == 'description':
            self.has_description = bool(attributes.get('content'))
        if tag == 'img':
            assert 'alt' in attributes, 'Image lacks alternative text'
        assert tag != 'script', 'This site does not need scripts or analytics'


def local_path(url):
    path = urlsplit(url).path
    destination = ROOT / path.lstrip('/')
    return destination / 'index.html' if path.endswith('/') else destination


def main():
    documents = {}
    for path in ROOT.rglob('*.html'):
        document = Document()
        text = path.read_text(encoding='utf-8')
        document.feed(text)
        assert document.h1_count == 1, f'Expected one page heading in {path}'
        assert document.has_description, f'Missing page description in {path}'
        assert 'mailto:chaos.aca@gmail.com' in document.links
        assert '/privacy/' in document.links and '/terms/' in document.links
        assert 'GOCSPX-' not in text, 'App credential must not be published'
        documents[path] = document
    assert len(documents) == 4
    for path, document in documents.items():
        for url in document.links + document.assets:
            if url.startswith('http:'):
                raise AssertionError('Public external links should use HTTPS')
            if url.startswith('/'):
                destination = local_path(url)
                assert destination.exists(), f'Broken local link: {url}'
                fragment = urlsplit(url).fragment
                if fragment:
                    assert fragment in documents[destination].ids, f'Unknown section: {url}'
            elif url.startswith('#'):
                assert url[1:] in document.ids
    privacy = (ROOT / 'privacy/index.html').read_text(encoding='utf-8')
    for disclosure in ('drive.file', 'Limited Use', 'refresh tokens', 'delete', 'not encrypted'):
        assert disclosure in privacy, f'Missing privacy disclosure: {disclosure}'
    assert (ROOT / 'assets/style.css').exists()
    print('Validated four pages, navigation, local assets, accessibility basics, contact, and Google data disclosures.')


if __name__ == '__main__':
    main()
