#!/usr/bin/env python3
"""Delta Juris: coletor conservador de metadados públicos.

Não transforma manchetes em teses, resumos ou questões jurídicas.
"""
from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import time
import unicodedata
import codecs
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'data' / 'updates.json'
TIMEOUT = 20
MAX_ITEMS = 10000
USER_AGENT = 'DeltaJurisEducationalCollector/2.1 (public metadata)'

# URLs candidatas: disponibilidade e formato precisam ser validados a cada execução.
FEEDS = {
    'STJ': [
        'https://processo.stj.jus.br/jurisprudencia/externo/InformativoFeed',
        'https://scon.stj.jus.br/SCON/JurisprudenciaEmTesesFeed',
        'https://scon.stj.jus.br/SCON/PesquisaProntaFeed',
    ],
}

STF_PAGE = 'https://portal.stf.jus.br/textos/verTexto.asp?servico=informativoSTF'
# Documento público oficial com número e data da edição.
STF_LATEST = 'https://www.stf.jus.br/arquivo/informativo/documento/informativo.htm'
STF_HTML = 'https://www.stf.jus.br/arquivo/informativo/documento/informativo{number}.htm'
STF_PDF = 'https://www.stf.jus.br/arquivo/cms/informativoSTF/anexo/Informativo_PDF/Informativo_stf_{number}.pdf'
RETRYABLE = {408, 429, 500, 502, 503, 504}
FETCH_LIMIT = 3_000_000
SOURCE_EXCEPTIONS = (urllib.error.URLError, TimeoutError, ValueError, ET.ParseError, OSError)

def fetch(url: str, limit: int = FETCH_LIMIT) -> tuple[bytes, str]:
    # Não repete requisições proibidas (401/403), nem contorna controles de acesso.
    req = urllib.request.Request(url, headers={
        'User-Agent': USER_AGENT,
        'Accept': 'application/rss+xml, application/atom+xml, application/xml, text/xml, text/html, application/pdf;q=0.8',
    })
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
                return response.read(limit), response.headers.get('Content-Type', '')
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRYABLE or attempt == 2:
                raise
            # Não insistir quando o servidor solicita espera longa.
            retry_after = exc.headers.get('Retry-After', '') if exc.headers else ''
            if retry_after:
                try:
                    wait = float(retry_after)
                except ValueError:
                    raise
                if wait > 15:
                    raise
                time.sleep(max(wait, 2 ** attempt))
            else:
                time.sleep(2 ** attempt)
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError('Tentativas de coleta esgotadas')


def decode_html(raw: bytes, content_type: str) -> str:
    candidates = []
    for header in (content_type, raw[:2048].decode('ascii', errors='ignore')):
        match = re.search(r'charset\s*=\s*["\']?([\w-]+)', header, re.I)
        if match:
            candidates.append(match.group(1))
    for encoding in candidates + ['utf-8-sig', 'cp1252', 'latin-1']:
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeError):
            continue
    raise ValueError('Codificação HTML desconhecida')


def clean(value: str | None) -> str:
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]*>', ' ', value or ''))).strip()


def valid_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme == 'https' and bool(parsed.netloc)


def normalized_date(value: str | None) -> str:
    if not value:
        return ''
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return dt.datetime.fromisoformat(value.replace('Z', '+00:00')).isoformat()
    except ValueError:
        return clean(value)


def category(title: str) -> str:
    # Classificação por palavras-chave; não é análise do mérito jurídico.
    rules = [
        ('Direito Processual Penal', r'pris[aã]o|habeas corpus|inquérito|prova ilícita|audiência de custódia|processo penal|anpp'),
        ('Direito Penal', r'crime|pena|tráfico|homicídio|furto|roubo|estupro|dosimetria'),
        ('Direito Constitucional', r'constituiç[aã]o|constitucional|direitos fundamentais|adi\b|adpf\b'),
        ('Direito Administrativo', r'administraç[aã]o pública|servidor|licitaç[aã]o|improbidade'),
        ('Direito Civil', r'responsabilidade civil|contrato|família|sucess[aã]o'),
    ]
    for label, pattern in rules:
        if re.search(pattern, title, re.IGNORECASE):
            return label
    return 'Não classificado'


def make_item(source: str, title: str, url: str, published: str = '') -> dict | None:
    title, url = clean(title), url.strip()
    if not title or not valid_url(url):
        return None
    return {
        'id': hashlib.sha256(url.encode('utf-8')).hexdigest()[:20],
        'source': source,
        'title': title,
        'url': url,
        'published': normalized_date(published),
        'category': category(title),
        'content_status': 'metadata_only',
        'verified_legal_summary': False,
    }


def parse_xml_with_fallback(raw: bytes, content_type: str) -> ET.Element:
    """Tenta XML original e uma reparação conservadora de codificação/entidades."""
    try:
        return ET.fromstring(raw)
    except ET.ParseError as first_error:
        charset_match = re.search(r'charset\s*=\s*["\']?([\w-]+)', content_type, re.I)
        charset = charset_match.group(1) if charset_match else 'utf-8'
        try:
            codecs.lookup(charset)
            decoded = raw.decode(charset, errors='replace')
        except (LookupError, UnicodeError):
            decoded = raw.decode('utf-8', errors='replace')
        # Remove declaração de encoding: agora a entrada é texto Unicode.
        decoded = re.sub(r'^\ufeff?\s*<\?xml[^>]*\?>', '', decoded, count=1, flags=re.I)
        # Remove caracteres de controle proibidos em XML 1.0.
        decoded = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', decoded)
        # Corrige apenas & isolados, sem alterar entidades XML válidas.
        decoded = re.sub(r'&(?!#(?:[0-9]+|x[0-9a-fA-F]+);|[a-zA-Z][a-zA-Z0-9._:-]*;)', '&amp;', decoded)
        try:
            return ET.fromstring(decoded)
        except ET.ParseError as second_error:
            raise ValueError(f'XML inválido; original: {first_error}; após reparo: {second_error}') from second_error


def parse_feed(source: str, url: str) -> list[dict]:
    raw, content_type = fetch(url)
    sample = raw[:300].lstrip().lower()
    if b'<html' in sample or b'<!doctype html' in sample:
        raise ValueError(f'HTML recebido em vez de RSS/Atom ({content_type})')
    try:
        root = parse_xml_with_fallback(raw, content_type)
    except ValueError as exc:
        raise ValueError(f'XML/RSS inválido ({content_type}): {exc}') from exc
    result = []
    for entry in root.findall('.//item')[:60]:
        item = make_item(source, entry.findtext('title') or '', entry.findtext('link') or '', entry.findtext('pubDate') or '')
        if item:
            result.append(item)
    atom = {'a': 'http://www.w3.org/2005/Atom'}
    for entry in root.findall('.//a:entry', atom)[:60]:
        links = entry.findall('a:link', atom)
        link = next((el.get('href', '') for el in links if el.get('rel', 'alternate') == 'alternate'), '')
        item = make_item(source, entry.findtext('a:title', default='', namespaces=atom),
                         urljoin(url, link), entry.findtext('a:published', default='', namespaces=atom)
                         or entry.findtext('a:updated', default='', namespaces=atom))
        if item:
            result.append(item)
    if not result:
        raise ValueError('Resposta XML válida, mas sem itens RSS/Atom reconhecidos')
    return result


def official_stf(url: str) -> bool:
    host = urlparse(url).hostname or ''
    return valid_url(url) and (host == 'stf.jus.br' or host.endswith('.stf.jus.br'))


class STFDocument(HTMLParser):
    """Extrai texto e links, sem executar JavaScript ou interpretar resumos."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.links = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.skip += 1
        if tag == 'a':
            href = dict(attrs).get('href')
            if href:
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


MONTHS = {
    'janeiro': 1, 'fevereiro': 2, 'marco': 3, 'abril': 4,
    'maio': 5, 'junho': 6, 'julho': 7, 'agosto': 8,
    'setembro': 9, 'outubro': 10, 'novembro': 11, 'dezembro': 12,
}


def fold(text: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold())
                   if not unicodedata.combining(c))


def stf_issue(raw: bytes, content_type: str) -> tuple[int, int, str, list[str]]:
    parser = STFDocument()
    parser.feed(decode_html(raw, content_type))
    head = fold(clean(' '.join(parser.parts)))[:18000]
    if 'informativo stf' not in head:
        raise ValueError('Resposta não identificada como Informativo STF')
    match = re.search(r'(?:n[º°o.]|edicao)\s*[.:]?\s*(\d{2,5})\s*/\s*(20\d{2})', head)
    # NFKD pode converter o indicador ordinal º para o.
    if not match:
        raise ValueError('Número e ano da edição do STF não reconhecidos')
    number, year = map(int, match.groups())
    date_match = re.search(r'data de divulgacao\s*:\s*(\d{1,2})\s+de\s+([a-z]+)\s+de\s+(20\d{2})', head)
    if date_match:
        day, month, date_year = date_match.groups()
        if month not in MONTHS:
            raise ValueError('Mês da edição do STF não reconhecido')
        date = dt.date(int(date_year), MONTHS[month], int(day))
    else:
        numeric = re.search(r'data de divulgacao\s*:\s*(\d{1,2})/(\d{1,2})/(20\d{2})', head)
        if not numeric:
            raise ValueError('Data de divulgação da edição do STF não reconhecida')
        day, month, date_year = map(int, numeric.groups())
        date = dt.date(date_year, month, day)
    if date.year != year or date > dt.datetime.now(dt.timezone.utc).date():
        raise ValueError('Data de divulgação incompatível com a edição')
    return number, year, date.isoformat(), parser.links


def edition_number(url: str) -> int | None:
    path = urlparse(url).path
    match = re.search(r'/informativo(?:_stf_)?(\d{2,5})\.(?:htm|html|pdf)$', path, re.I)
    return int(match.group(1)) if match else None


def stable_stf_url(number: int, year: int, published: str, links: list[str]) -> str:
    # A página informativo.htm muda de edição: o histórico precisa de URL permanente.
    # Prioriza links numerados realmente publicados e verifica antes de gravar.
    candidates = []
    for link in links:
        url = urljoin(STF_LATEST, link)
        if official_stf(url) and edition_number(url) == number:
            candidates.append(url.split('#', 1)[0])
    candidates += [STF_PDF.format(number=number), STF_HTML.format(number=number)]
    failures = []
    for url in dict.fromkeys(candidates):
        try:
            if urlparse(url).path.lower().endswith('.pdf'):
                raw, _ = fetch(url, limit=1024)
                if not raw.lstrip().startswith(b'%PDF-'):
                    raise ValueError('Resposta não é PDF')
            else:
                raw, content_type = fetch(url)
                candidate = stf_issue(raw, content_type)
                if candidate[:3] != (number, year, published):
                    raise ValueError('Documento não corresponde à edição')
            return url
        except SOURCE_EXCEPTIONS as exc:
            failures.append(f'{url}: {exc}')
    raise ValueError('Não foi possível verificar a URL permanente: ' + '; '.join(failures))


def collect_stf():
    """Tenta fontes oficiais distintas; não cria datas ou edições fictícias."""
    failed = []
    # Fonte principal: documento HTML público. Alternativa: página oficial de edições.
    for url in (STF_LATEST, STF_PAGE):
        try:
            raw, content_type = fetch(url)
            if url == STF_LATEST:
                number, year, published, links = stf_issue(raw, content_type)
                candidates = [(number, year, published, links)]
            else:
                parser = STFDocument()
                parser.feed(decode_html(raw, content_type))
                edition_links = {}
                for href in parser.links:
                    link = urljoin(url, href)
                    number = edition_number(link)
                    if official_stf(link) and number:
                        edition_links.setdefault(number, []).append(link)
                if not edition_links:
                    raise ValueError('Nenhum link numerado de edição encontrado')
                # Valida a edição mais recente em documento HTML, não no calendário.
                number = max(edition_links)
                html_urls = [u for u in edition_links[number] if urlparse(u).path.lower().endswith(('.htm', '.html'))]
                html_urls.append(STF_HTML.format(number=number))
                candidates = []
                for link in dict.fromkeys(html_urls):
                    try:
                        doc, ctype = fetch(link)
                        n, y, date, links = stf_issue(doc, ctype)
                        if n != number:
                            raise ValueError('Número da edição não confere')
                        candidates.append((n, y, date, links + edition_links[number]))
                        break
                    except SOURCE_EXCEPTIONS as exc:
                        print(f'[STF] Documento de edição indisponível: {link}: {exc}')
                if not candidates:
                    raise ValueError('Não foi possível confirmar a data da edição numerada')
            items = []
            for number, year, published, links in candidates:
                permanent_url = stable_stf_url(number, year, published, links)
                item = make_item('STF', f'Informativo STF {number}/{year}', permanent_url, published)
                if item:
                    items.append(item)
            if not items:
                raise ValueError('Nenhuma edição confirmada')
            print(f'[STF] OK: {items[0]["title"]}; divulgação {items[0]["published"]}; fonte {url}')
            return items, url, failed
        except SOURCE_EXCEPTIONS as exc:
            print(f'[STF] FALHA: {url}: {exc}')
            failed.append({'source': 'STF', 'url': url, 'message': str(exc)[:250]})
    return [], None, failed


def merge_item(indexed: dict, item: dict) -> None:
    old_item = indexed.get(item['url'], {})
    # Nunca substitui data conhecida por ausência de data.
    if not item['published']:
        item['published'] = old_item.get('published', '')
    indexed[item['url']] = {**old_item, **item}


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    old = {}
    if OUTPUT.exists():
        try:
            old = json.loads(OUTPUT.read_text(encoding='utf-8-sig'))
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f'Histórico ilegível; arquivo preservado: {exc}')
        if not isinstance(old, dict) or not isinstance(old.get('items'), list):
            raise SystemExit('Formato do histórico inesperado; arquivo preservado')
        if any(not isinstance(x, dict) or not isinstance(x.get('url'), str)
               or not x['url'] for x in old['items']):
            raise SystemExit('Registro histórico inválido; arquivo preservado')
    previous = old.get('items', [])
    indexed = {x['url']: x for x in previous}
    previous_urls = set(indexed)
    errors, statuses = [], []
    current_count = 0

    for source, urls in FEEDS.items():
        for url in urls:
            try:
                items = parse_feed(source, url)
                current_count += len(items)
                for item in items:
                    merge_item(indexed, item)
                statuses.append({'source': source, 'url': url, 'status': 'ok', 'count': len(items)})
                print(f'[{source}] OK: {len(items)} registros; {url}')
            except SOURCE_EXCEPTIONS as exc:
                errors.append({'source': source, 'url': url, 'message': str(exc)[:250]})
                statuses.append({'source': source, 'url': url, 'status': 'error', 'count': 0})
                print(f'[{source}] FALHA: {url}: {exc}')

    items, used_url, stf_failures = collect_stf()
    if items:
        current_count += len(items)
        for item in items:
            # Reutiliza o URL/ID já registrado para a mesma edição, quando identificável.
            number = edition_number(item['url'])
            existing = next((u for u, record in indexed.items()
                             if record.get('source') == 'STF' and official_stf(u)
                             and edition_number(u) == number), None)
            if existing:
                item['url'] = existing
                item['id'] = indexed[existing].get('id') or hashlib.sha256(existing.encode()).hexdigest()[:20]
            merge_item(indexed, item)
        statuses.append({'source': 'STF', 'url': used_url, 'status': 'ok', 'count': len(items)})
        # As falhas de caminhos alternativos ficam no log, sem erro no Radar
        # quando outra fonte oficial realmente entregou a edição.
    else:
        message = ' | '.join(f"{e['url']}: {e['message']}" for e in stf_failures)
        errors.append({'source': 'STF', 'url': STF_LATEST, 'message': message[:500]})
        statuses.append({'source': 'STF', 'url': STF_LATEST, 'status': 'error', 'count': 0})

    # Mantém ordem de descoberta e todos os registros existentes.
    fresh = [x for u, x in indexed.items() if u not in previous_urls]
    old_items = [indexed[u] for u in dict.fromkeys(x['url'] for x in previous)]
    # O limite aplica-se aos itens novos; não apaga registros históricos.
    items = fresh[:max(0, MAX_ITEMS - len(old_items))] + old_items
    payload = {
        'schema_version': 2,
        'updated_at': dt.datetime.now(dt.timezone.utc).isoformat(),
        'items': items,
        'sources_status': statuses,
        'errors': errors,
        'stats': {'fetched': current_count, 'stored': len(items), 'failed_sources': len(errors)},
    }
    temporary = OUTPUT.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temporary, OUTPUT)
    print(f"Collected {current_count}; stored {len(items)}; source errors {len(errors)}")


if __name__ == '__main__':
    main()
