#!/usr/bin/env python3
"""Delta Juris — índice de acórdãos individuais a partir de dados abertos do STJ.

Não altera data/updates.json, bancos de questões, nem contas de usuários.
A classificação é automática e provisória; não produz teses ou resumos fictícios.
Os textos completos são usados em memória para classificação, e não republicados.
"""
from __future__ import annotations
import argparse
import collections
import datetime as dt
import json
import os
from pathlib import Path
import re
import time
import unicodedata
import urllib.error
import urllib.request
from urllib.parse import urlencode, urljoin, urlparse
from html.parser import HTMLParser

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "jurisprudencia"
BASE = "https://dadosabertos.web.stj.jus.br"
DATASETS = [
    "corte-especial", "primeira-secao", "segunda-secao", "terceira-secao",
    "primeira-turma", "segunda-turma", "terceira-turma",
    "quarta-turma", "quinta-turma", "sexta-turma",
]
USER_AGENT = "DeltaJurisOpenDataCollector/1.0 (educational search index)"
LIMIT = 45 * 1024 * 1024
SCHEMA = 1

# Rótulos de assuntos para concursos. Padrões são sinais, não conclusões jurídicas.
# Um julgado pode ter assuntos de disciplinas distintas.
TAXONOMY = {
"DIREITO_PENAL": ("Direito Penal", {
    "Teoria do crime": r"\b(dolo eventual|culpa consciente|erro de tipo|erro de proibicao|crime impossivel|legitima defesa|estado de necessidade|nexo causal|insignificancia|tipicidade material|arrependimento posterior|concurso de pessoas)\b",
    "Pena e dosimetria": r"\b(dosimetria|pena.base|maus antecedentes|reincidencia|atenuante|agravante|regime inicial|substituicao da pena|concurso formal|crime continuado|concurso material)\b",
    "Crimes contra a pessoa": r"\b(homicidio|feminicidio|lesao corporal|infanticidio|omissao de socorro|ameaca|perseguicao)\b",
    "Crimes contra o patrimônio": r"\b(furto|roubo|latrocinio|extorsao|estelionato|receptacao|apropriacao indebita)\b",
    "Crimes contra a Administração e fé pública": r"\b(peculato|concussao|corrupcao passiva|corrupcao ativa|prevaricacao|falsidade ideologica|uso de documento falso|falsa identidade)\b",
    "Crimes contra a dignidade sexual": r"\b(estupro|importunacao sexual|assedio sexual|exploracao sexual)\b",
    "Prescrição e punibilidade": r"\b(prescricao penal|prescricao da pretensao punitiva|prescricao da pretensao executoria|extincao da punibilidade|perdao judicial|abolitio criminis)\b",
}),
"PROCESSO_PENAL": ("Direito Processual Penal", {
    "Inquérito e investigação": r"\b(inquerito policial|indiciamento|investigacao criminal|acordo de nao persecucao penal|anpp|arquivamento do inquerito)\b",
    "Provas": r"\b(prova ilicita|prova emprestada|cadeia de custodia|reconhecimento de pessoa|reconhecimento pessoal|reconhecimento fotografico|busca domiciliar|busca pessoal|interceptacao telefonica|quebra de sigilo|depoimento policial)\b",
    "Prisões e cautelares": r"\b(prisao preventiva|prisao temporaria|prisao em flagrante|audiencia de custodia|liberdade provisoria|medidas cautelares diversas|prisao domiciliar|excesso de prazo)\b",
    "Ação penal e competência": r"\b(acao penal|denuncia inepta|recebimento da denuncia|competencia criminal|tribunal do juri|pronuncia|queixa.crime|justa causa para a acao penal)\b",
    "Recursos e ações autônomas": r"\b(habeas corpus|revisao criminal|apelacao criminal|recurso em sentido estrito|nulidade processual penal)\b",
}),
"EXECUCAO_PENAL": ("Execução Penal", {
    "Progressão de regime": r"\b(progressao de regime|regressao de regime|exame criminologico|requisito objetivo.*progressao)\b",
    "Benefícios e incidentes": r"\b(remicao|livramento condicional|falta grave|saida temporaria|indulto|comutacao|unificacao de penas|detração|detracao|execucao penal)\b",
}),
"LEGISLACAO_PENAL_ESPECIAL": ("Legislação Penal Especial", {
    "Lei de Drogas": r"\b(trafico de drogas|trafico de entorpecentes|trafico privilegiado|associacao para o trafico|lei de drogas|lei 11[.]?343)\b",
    "Violência doméstica": r"\b(maria da penha|violencia domestica|medidas protetivas de urgencia)\b",
    "Organizações criminosas e lavagem": r"\b(organizacao criminosa|colaboracao premiada|lavagem de dinheiro|ocultacao de bens|lei 12[.]?850)\b",
    "Crimes hediondos": r"\b(crime[s]? hediondo[s]?|equiparado a hediondo)\b",
    "Armas, abuso de autoridade e trânsito": r"\b(estatuto do desarmamento|porte ilegal de arma|posse ilegal de arma|abuso de autoridade|embriaguez ao volante|codigo de transito brasileiro)\b",
}),
"CONSTITUCIONAL": ("Direito Constitucional", {
    "Direitos fundamentais": r"\b(direitos fundamentais|liberdade de expressao|liberdade religiosa|direito a saude|liberdade de imprensa|igualdade material|dignidade da pessoa humana|inviolabilidade domiciliar)\b",
    "Controle de constitucionalidade": r"\b(controle de constitucionalidade|reserva de plenario|sumula vinculante|acao direta de inconstitucionalidade|repercussao geral|modulacao de efeitos)\b",
    "Organização do Estado e dos Poderes": r"\b(competencia legislativa|federalismo|separacao dos poderes|imunidade parlamentar|foro por prerrogativa|intervencao federal)\b",
    "Remédios constitucionais": r"\b(mandado de injuncao|habeas data|acao popular|mandado de seguranca coletivo)\b",
}),
"ADMINISTRATIVO": ("Direito Administrativo", {
    "Agentes públicos e concursos": r"\b(concurso publico|nomeacao de candidato|cadastro de reserva|servidor publico|processo administrativo disciplinar|acumulacao de cargos|teto remuneratorio|servidor temporario)\b",
    "Licitações e contratos": r"\b(licitacao|contrato administrativo|pregao|dispensa de licitacao|inexigibilidade|lei 14[.]?133)\b",
    "Improbidade administrativa": r"\b(improbidade administrativa|ato improbo|lei 8[.]?429|lei 14[.]?230)\b",
    "Atos e processo administrativo": r"\b(ato administrativo|processo administrativo|poder de policia|autotutela|discricionariedade administrativa|sancao administrativa)\b",
    "Responsabilidade do Estado e serviços": r"\b(responsabilidade civil do estado|responsabilidade estatal|concessao de servico publico|servico publico|desapropriacao|servidao administrativa)\b",
}),
"CIVIL": ("Direito Civil", {
    "Pessoas e personalidade": r"\b(direitos da personalidade|capacidade civil|nome civil|imagem da pessoa|curatela|desconsideracao da personalidade juridica)\b",
    "Obrigações e contratos": r"\b(inadimplemento|boa.fe objetiva|contrato de compra e venda|contrato de locacao|contrato de seguro|clausula penal|obrigacao solidaria|prescricao civil|enriquecimento sem causa)\b",
    "Responsabilidade civil": r"\b(responsabilidade civil|dano moral|dano material|perda de uma chance|indenizacao por danos)\b",
    "Direitos reais": r"\b(usucapiao|direito de propriedade|condominio|usufruto|posse de imovel|servidao predial|direito real)\b",
    "Família e sucessões": r"\b(uniao estavel|alimentos|guarda compartilhada|partilha de bens|inventario|heranca|sucessao testamentaria|regime de bens|paternidade)\b",
}),
"PROCESSO_CIVIL": ("Direito Processual Civil", {
    "Jurisdição, competência e partes": r"\b(competencia absoluta|competencia relativa|conflito de competencia|legitimidade ativa|legitimidade passiva|litisconsorcio|intervencao de terceiros|juizo arbitral)\b",
    "Tutelas, provas e atos": r"\b(tutela provisoria|tutela de urgencia|tutela de evidencia|onus da prova|citacao valida|intimacao pessoal|negocio juridico processual)\b",
    "Recursos e precedentes": r"\b(agravo de instrumento|recurso especial repetitivo|embargos de declaracao|acao rescisoria|precedente vinculante|irdr|incidente de assuncao de competencia|honorarios recursais)\b",
    "Execução e cumprimento de sentença": r"\b(cumprimento de sentenca|execucao de titulo|impugnacao ao cumprimento|embargos a execucao|penhora|impenhorabilidade|bem de familia|fraude a execucao|prescricao intercorrente)\b",
    "Fazenda pública e honorários": r"\b(honorarios advocaticios|honorarios sucumbenciais|remessa necessaria|precatorio|requisicao de pequeno valor|gratuidade da justica)\b",
}),
"TRIBUTARIO": ("Direito Tributário", {
    "Crédito e obrigação tributária": r"\b(credito tributario|lancamento tributario|responsabilidade tributaria|decadencia tributaria|prescricao tributaria|compensacao tributaria|repeticao de indebito tributario)\b",
    "Impostos, taxas e imunidades": r"\b(icms|issqn|iss|iptu|itbi|itcmd|imposto de renda|contribuicao social|imunidade tributaria|isencao tributaria|taxa de fiscalizacao|pis.cofins)\b",
    "Execução fiscal": r"\b(execucao fiscal|certidao de divida ativa|redirecionamento da execucao|excecao de pre.executividade)\b",
}),
"EMPRESARIAL": ("Direito Empresarial", {
    "Recuperação e falência": r"\b(recuperacao judicial|recuperacao extrajudicial|falencia|credito concursal|stay period|administrador judicial)\b",
    "Sociedades e títulos": r"\b(sociedade empresaria|dissolucao parcial de sociedade|titulo de credito|nota promissoria|duplicata|cheque prescrito|direito societario|marca registrada)\b",
}),
"CONSUMIDOR": ("Direito do Consumidor", {
    "Responsabilidade pelo produto ou serviço": r"\b(fato do produto|vicio do produto|fato do servico|vicio do servico|relacao de consumo|codigo de defesa do consumidor|fornecedor de servicos)\b",
    "Contratos, bancos e planos de saúde": r"\b(clausula abusiva|pratica abusiva|plano de saude|superendividamento|cadastro de inadimplentes|fraude bancaria|consumidor por equiparacao|inversao do onus da prova)\b",
}),
"AMBIENTAL": ("Direito Ambiental", {
    "Responsabilidade e dano ambiental": r"\b(dano ambiental|responsabilidade ambiental|reparacao ambiental|poluicao|crime ambiental|principio do poluidor.pagador)\b",
    "Licenciamento e áreas protegidas": r"\b(licenciamento ambiental|area de preservacao permanente|reserva legal|unidade de conservacao|protecao ambiental|codigo florestal|embargo ambiental)\b",
}),
"PREVIDENCIARIO": ("Direito Previdenciário", {
    "Benefícios e segurados": r"\b(beneficio previdenciario|aposentadoria|auxilio.doenca|auxilio.acidente|pensao por morte|segurado especial|tempo de contribuicao|tempo de servico especial|beneficio assistencial)\b",
    "Custeio previdenciário": r"\b(contribuicao previdenciaria|custeio previdenciario|salario de contribuicao|regime geral de previdencia)\b",
}),
"CRIANCA_ADOLESCENTE": ("Direito da Criança e do Adolescente", {
    "Proteção integral e socioeducação": r"\b(estatuto da crianca e do adolescente|ato infracional|medida socioeducativa|internacao de adolescente|acolhimento institucional|adocao de crianca|poder familiar)\b",
}),
"ELEITORAL": ("Direito Eleitoral", {
    "Direitos políticos e ilícitos eleitorais": r"\b(inelegibilidade|crime eleitoral|registro de candidatura|propaganda eleitoral|captacao ilicita de sufragio|justica eleitoral)\b",
}),
"TRABALHISTA": ("Direito do Trabalho", {
    "Relações de trabalho": r"\b(vinculo empregaticio|contrato de trabalho|acidente de trabalho|verbas trabalhistas|credito trabalhista|justica do trabalho)\b",
}),
"FINANCEIRO": ("Direito Financeiro", {
    "Orçamento e responsabilidade fiscal": r"\b(lei de responsabilidade fiscal|orcamento publico|despesa publica|credito adicional|renuncia de receita|limite de despesa com pessoal|prestacao de contas publica)\b",
}),
"AGRARIO": ("Direito Agrário", {
    "Propriedade rural e reforma agrária": r"\b(reforma agraria|imovel rural|funcao social da propriedade rural|terra devoluta|arrendamento rural|parceria rural|desapropriacao agraria)\b",
}),
"DIREITOS_HUMANOS": ("Direitos Humanos", {
    "Tratados e proteção internacional": r"\b(convencao americana sobre direitos humanos|corte interamericana|tratado internacional de direitos humanos|refugiado|controle de convencionalidade|pacto de sao jose)\b",
}),
"INTERNACIONAL": ("Direito Internacional", {
    "Cooperação e jurisdição internacional": r"\b(homologacao de sentenca estrangeira|carta rogatoria|cooperacao juridica internacional|extradicao|imunidade de jurisdicao|conflito de leis no espaco)\b",
}),
}
# Chave estável de matéria para os arquivos JSON.
RULES = [(slug.lower(), disc, topic, re.compile(pattern)) for slug,(disc,topics) in TAXONOMY.items() for topic,pattern in topics.items()]

def fold(value):
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(c))

def txt(value):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return re.sub(r"\s+", " ", str(value)).strip()
    return ""

def official(url):
    p = urlparse(url)
    return p.scheme == "https" and p.hostname == "dadosabertos.web.stj.jus.br" and not p.username and not p.password and p.port in (None, 443)

class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not official(newurl):
            raise ValueError("Redirecionamento para fora do portal oficial")
        return super().redirect_request(req, fp, code, msg, headers, newurl)

OPENER = urllib.request.build_opener(OfficialRedirect())

def fetch(url, limit=LIMIT):
    if not official(url):
        raise ValueError("URL não autorizada")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.8"})
    with OPENER.open(req, timeout=45) as response:
        raw = response.read(limit+1)
        if len(raw) > limit:
            raise ValueError(f"Arquivo ultrapassa {limit//1024//1024} MiB; não importado")
        return raw

def json_bytes(raw):
    return json.loads(raw.decode("utf-8-sig"))

# Fallback oficial: os links de download são publicados na página do conjunto.
class Downloads(HTMLParser):
    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.urls = base, []
    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.urls.append(urljoin(self.base, href))

def dated_resource(url, slug, label=""):
    if not official(url) or urlparse(url).query:
        return None
    match = re.fullmatch(r"/dataset/[^/]+/resource/([0-9a-fA-F-]{36})/download/(\d{8})\.json", urlparse(url).path, re.I)
    if not match:
        return None
    rid, ymd = match.groups()
    try:
        date = dt.datetime.strptime(ymd, "%Y%m%d").date().isoformat()
    except ValueError:
        return None
    return {"id": rid.lower(), "date": date, "url": url, "dataset": slug,
            "source": f"{BASE}/dataset/{slug}/resource/{rid}"}

def discover(group):
    slug = "espelhos-de-acordaos-" + group
    page = f"{BASE}/dataset/{slug}"
    api = BASE + "/api/3/action/package_show?" + urlencode({"id": slug})
    errors = []
    for kind in ("api", "pagina"):
        try:
            if kind == "api":
                response = json_bytes(fetch(api, 5*1024*1024))
                if response.get("success") is not True:
                    raise ValueError("Metadados CKAN não confirmados")
                resources = response["result"]["resources"]
                urls = [r.get("url", "") for r in resources if isinstance(r, dict)]
            else:
                parser = Downloads(page)
                parser.feed(fetch(page, 5*1024*1024).decode("utf-8", "replace"))
                urls = parser.urls
            found = {}
            for url in urls:
                if isinstance(url, str):
                    resource = dated_resource(url, slug)
                    if resource:
                        found[resource["id"]] = resource
            if not found:
                raise ValueError("Nenhum arquivo mensal JSON identificado")
            return sorted(found.values(), key=lambda r: (r["date"], r["id"]), reverse=True)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            errors.append(f"{kind}: {e}")
    raise ValueError("; ".join(errors))

def parse_date(value):
    s = txt(value)
    for pattern, fmt in [(r"\b\d{2}/\d{2}/\d{4}\b", "%d/%m/%Y"), (r"\b\d{4}-\d{2}-\d{2}\b", "%Y-%m-%d"), (r"\b\d{8}\b", "%Y%m%d")]:
        m = re.search(pattern, s)
        if m:
            try:
                return dt.datetime.strptime(m.group(), fmt).date().isoformat()
            except ValueError:
                return None
    return None

def classify(row):
    # Peso reforçado na abertura da ementa, no tema oficial e na tese, quando presentes.
    ementa = txt(row.get("ementa"))
    tema = txt(row.get("tema"))
    tese = txt(row.get("teseJuridica"))
    head = fold(ementa[:900])
    full = fold(ementa[:16000])
    official_text = fold(tema + " " + tese)
    hits = []
    for slug, disc, topic, pattern in RULES:
        score = 5*bool(pattern.search(official_text)) + 3*bool(pattern.search(head)) + bool(pattern.search(full))
        if score:
            hits.append((score, slug, disc, topic))
    if not hits:
        return None
    # Empate não é certeza: preserva alternativas e marca revisão.
    hits.sort(key=lambda x: (-x[0], x[1], x[3]))
    score, slug, disc, topic = hits[0]
    return slug, disc, topic, [{"disciplina": d, "assunto": t} for _,_,d,t in hits[1:7]], score

def normalize(row, resource):
    if not isinstance(row, dict):
        return None, "invalido"
    ident = txt(row.get("id"))
    processo = txt(row.get("numeroProcesso"))
    classe = txt(row.get("siglaClasse"))
    if not (re.fullmatch(r"\d{1,20}", ident) and re.fullmatch(r"\d{1,20}", processo) and classe and txt(row.get("ementa"))):
        return None, "invalido"
    if fold(txt(row.get("tipoDeDecisao"))) != "acordao":
        return None, "outro_tipo"
    classification = classify(row)
    if not classification:
        return None, "sem_classificacao"
    slug, disc, topic, alternatives, score = classification
    date = parse_date(row.get("dataDecisao"))
    pub = parse_date(row.get("dataPublicacao"))
    registration = txt(row.get("numeroRegistro"))
    individual_link = None
    if re.fullmatch(r"\d{12}", registration) and pub:
        fmt = dt.date.fromisoformat(pub).strftime("%d/%m/%Y")
        individual_link = "https://scon.stj.jus.br/SCON/GetInteiroTeorDoAcordao?" + urlencode({"num_registro": registration, "dt_publicacao": fmt})
    return {
        "id": "STJ-" + str(int(ident)),
        "tribunal": "STJ",
        "tipo": "acordao",
        "processo": f"{classe} {processo}",
        "numero_registro": registration,
        "orgao_julgador": txt(row.get("nomeOrgaoJulgador")),
        "relator": txt(row.get("ministroRelator")),
        "data_julgamento": date,
        "data_publicacao": pub,
        "disciplina_id": slug, "disciplina": disc, "assunto": topic,
        "assuntos_relacionados": alternatives,
        "classificacao": "automatica_pendente_revisao",
        "pontuacao_classificacao": score,
        "titulo": f"{topic} — {classe} {processo}",
        "tese": None, "resumo": None, "exemplo": None,
        "status": "pendente_verificacao", "vigencia": "nao_verificada",
        "fonte": {"nome": "STJ — Dados Abertos (espelho de acórdão)",
                  "url": resource["source"], "arquivo_json": resource["url"],
                  "id_original": ident, "data_extracao": resource["date"],
                  "atribuicao": "Superior Tribunal de Justiça (STJ)"},
        "consulta_oficial": "https://scon.stj.jus.br/SCON/",
        "inteiro_teor": individual_link,
        "tese_disponivel_na_fonte": bool(txt(row.get("teseJuridica"))),
    }, "classificado"

def rows_for(resource):
    raw = json_bytes(fetch(resource["url"]))
    if not isinstance(raw, list) or not raw:
        raise ValueError("Formato de coleção inesperado ou vazio (esperada lista de espelhos)")
    # Exige que os campos principais realmente existam; não aceita silenciosamente API diferente.
    if not any(isinstance(r, dict) and {"id","numeroProcesso","ementa","tipoDeDecisao"}.issubset(r) for r in raw[:100]):
        raise ValueError("Estrutura do espelho de acórdão não reconhecida")
    return raw

def merge(old, item):
    if not old:
        return item
    if item["fonte"]["data_extracao"] < old.get("fonte", {}).get("data_extracao", ""):
        return old
    # Revisões editoriais nunca são apagadas pela atualização automática.
    if old.get("status") != "pendente_verificacao" or old.get("tese") or old.get("resumo") or old.get("exemplo"):
        return old
    return item

def read_existing(directory):
    path = directory/"manifest.json"
    if not path.exists():
        if directory.exists() and any(directory.glob("materia-*.json")):
            raise ValueError("Arquivos de matérias sem manifesto; não serão sobrescritos")
        return {}, {}, 0
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != SCHEMA:
        raise ValueError("Versão do manifesto incompatível")
    records = {}
    for subject in manifest["disciplinas"]:
        filename = subject["arquivo"]
        if not re.fullmatch(r"materia-[a-z0-9_]+\.json", filename):
            raise ValueError("Nome de arquivo inválido")
        items = json.loads((directory/filename).read_text(encoding="utf-8"))
        if not isinstance(items, list) or len(items) != subject["total"]:
            raise ValueError("Quantidade diferente do manifesto; histórico preservado")
        for item in items:
            if item["id"] in records:
                raise ValueError("ID duplicado no histórico")
            records[item["id"]] = item
    if len(records) != manifest["total"]:
        raise ValueError("Total do histórico não confere")
    processed = manifest.get("arquivos_processados", {})
    if not isinstance(processed, dict):
        raise ValueError("Controle histórico incompatível")
    return records, processed, manifest.get("total", 0)

def write_json(path, obj):
    # JSON compacto reduz o peso no GitHub Pages.
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
    tmp = path.with_suffix(path.suffix+".tmp")
    tmp.write_text(raw, encoding="utf-8")
    os.replace(tmp, path)

def publish(directory, records, processed, errors, stats, since):
    directory.mkdir(parents=True, exist_ok=True)
    grouped = collections.defaultdict(list)
    for record in records.values():
        grouped[record["disciplina_id"]].append(record)
    disciplines = []
    for slug, items in sorted(grouped.items()):
        items.sort(key=lambda x: (x.get("data_publicacao") or "", x["id"]), reverse=True)
        file = f"materia-{slug}.json"
        counts = collections.Counter(x["assunto"] for x in items)
        write_json(directory/file, items)
        disciplines.append({"id": slug, "nome": items[0]["disciplina"], "arquivo": file, "total": len(items),
                            "assuntos": dict(sorted(counts.items()))})
    manifest = {"schema_version": SCHEMA, "atualizado_em": dt.datetime.now(dt.timezone.utc).isoformat(),
                "total": len(records), "verificados": sum(x.get("status")=="verificado" for x in records.values()),
                "desde": since, "disciplinas": disciplines, "arquivos_processados": processed,
                "falhas": errors, "estatisticas_coleta": stats,
                "nota": "Índice de acórdãos individuais; classificação preliminar. Tese, resumo e vigência só após revisão."}
    write_json(directory/"manifest.json", manifest)

def run(args):
    records, processed, previous = read_existing(args.output)
    failed, stats = [], collections.Counter()
    catalogs_ok = 0
    for group in DATASETS:
        try:
            resources = discover(group)
            catalogs_ok += 1
        except (OSError, ValueError) as e:
            failed.append({"orgao": group, "erro": str(e)[:400]})
            print(f"[STJ] {group}: FALHA catálogo — {e}")
            continue
        pending = [r for r in resources if r["date"] >= args.desde and r["id"] not in processed]
        print(f"[STJ] {group}: {len(resources)} arquivos mensais localizados, {len(pending)} pendentes")
        for resource in pending[:args.arquivos_por_orgao]:
            try:
                raw = rows_for(resource)
                batch = collections.Counter()
                incoming = {}
                for row in raw:
                    item, status = normalize(row, resource)
                    batch[status] += 1
                    if item:
                        incoming[item["id"]] = merge(incoming.get(item["id"]) or records.get(item["id"]), item)
                if batch["invalido"] > max(10, len(raw)//10):
                    raise ValueError(f"Campos faltantes em {batch['invalido']} de {len(raw)} registros; revisão de formato necessária")
                # Só marca arquivo como processado depois de toda a importação.
                records.update(incoming)
                processed[resource["id"]] = {"dataset": resource["dataset"], "data": resource["date"],
                                              "registros": len(raw), "classificados": batch["classificado"]}
                stats.update(batch)
                stats["arquivos"] += 1
                print(f"[STJ] OK {group} {resource['date']}: {len(raw)} lidos, {batch['classificado']} classificados")
            except (OSError, ValueError, TypeError, KeyError) as e:
                failed.append({"orgao": group, "arquivo": resource["url"], "erro": str(e)[:400]})
                print(f"[STJ] FALHA {group} {resource['date']}: {e}")
            time.sleep(0.5)
    if not catalogs_ok or (not stats["arquivos"] and failed):
        raise SystemExit("Nenhuma importação realizada e há falhas. Histórico não alterado: veja os logs.")
    if not records:
        raise SystemExit("Nenhum acórdão classificado. Nada publicado: verifique os dados e a taxonomia.")
    stats["novos_acordaos"] = len(records)-previous
    stats["total"] = len(records)
    publish(args.output, records, processed, failed, dict(stats), args.desde)
    print(f"TOTAL DE ACÓRDÃOS INDIVIDUAIS: {len(records)} | novos: {stats['novos_acordaos']} | arquivos: {stats['arquivos']} | falhas: {len(failed)}")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--desde", default="2024-01-01", type=str, help="Data mínima dos arquivos mensais")
    parser.add_argument("--arquivos-por-orgao", default=1, type=int, choices=(1,2,3))
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    try:
        if dt.date.fromisoformat(args.desde).isoformat() != args.desde:
            raise ValueError()
    except ValueError:
        parser.error("--desde deve ter formato AAAA-MM-DD")
    run(args)

if __name__ == "__main__":
    main()
