from __future__ import annotations

import json
import os
import re
from typing import Any


from .ollama import OllamaClient
from .operational_logging import redact
from .schemas import QueryPlan
from .planner_coverage import require_covered_plan
from .geography import resolve_plan_geography
from .semantic_normalizer import normalize_plan


PLANNER = """
Você é o planner de um explorador de dados públicos do SI-PNI.

REGRA CRÍTICA:
NUNCA invente ano, mês, dia, UF, município, vacina ou período.
Uma pergunta que pede explicação documental junto com uma contagem continua sendo
uma consulta analítica de contagem; não peça campos adicionais por causa da explicação.
Um mês nomeado com ano (por exemplo, "janeiro de 2020") é uma competência mensal
completa. NUNCA peça "day" para uma consulta mensal. Só identifique dia quando
o usuário pedir explicitamente uma data ou granularidade diária.

Se uma informação necessária estiver ausente, use:

status = "needs_clarification"

e preencha:
- missing
- clarification_question

Exemplos:

Pergunta:
"Quantas doses foram aplicadas em Canoas em maio?"

Resposta esperada:
{
  "status": "needs_clarification",
  "missing": ["year", "uf"],
  "clarification_question": "De qual ano e UF?",
  "operation": "count",
  "year": null,
  "month": 5,
  "uf": null,
  "municipality_name": "Canoas"
}

Pergunta:
"Quantas doses foram aplicadas em Canoas em 2026?"

Isso NÃO significa mês ausente.
O usuário pediu o ano inteiro.

Pergunta:
"Quantas doses foram aplicadas em Canoas?"

Resposta:
{
  "status": "needs_clarification",
  "missing": ["period"],
  "clarification_question": "Qual período você deseja consultar?"
}

Nunca escolha um ano por conta própria.
Nunca complete informação ausente por inferência ou conveniência.
Consultas para um dia específico ou com granularidade diária não são suportadas.
Nunca transforme um pedido diário em agregado mensal ou anual. Se identificar um
dia no pedido, informe day no plano; o backend devolverá uma mensagem explícita.

ANÁLISE TEMPORAL DERIVADA:
- Use operation="temporal" e temporal_analysis={"order": 1|2|3,
  "metric": "doses", "granularity": "monthly", "comparison": "mom"|"yoy"}.
- "interanual", "YoY", "mesmo mês do ano anterior", "em relação ao ano anterior"
  → comparison="yoy", order=1 se nenhuma ordem de diferença finita foi solicitada.
- "mês anterior", "mensal" → comparison="mom". Não troque automaticamente por sazonalidade.
- YoY compara t com t-12 meses de calendário; é independente de delta_1/2/3.
  O backend consultará explicitamente a referência histórica, sem ampliar o período principal.
- "variação mensal", "crescimento mensal" → order=1.
- "acelerando", "aceleração", "desaceleração", "crescimento perdendo força" → order=2.
- "mudança da aceleração", "terceira diferença" → order=3.
- O período usa start_year/start_month/end_year/end_month.
- O intervalo mensal pode conter no máximo 36 meses, inclusive.
- Intervalos de anos inteiros, como "de 2024 a 2025", "entre 2024 e 2025" ou
  "2024 até 2025", significam janeiro do primeiro ano a dezembro do último,
  inclusive. Não peça meses adicionais: é uma convenção de calendário.
- Meses explicitamente solicitados sempre prevalecem. "Janeiro a junho de
  2024 em relação a 2025" pede comparação dos mesmos meses em anos diferentes,
  não um intervalo contínuo nem anos inteiros. Para a comparação adjacente
  2025 versus 2024, use janeiro-junho/2025 como período principal e comparison="yoy".
  Se a direção da comparação ou os anos de referência forem ambíguos, peça esclarecimento.
  Comparações com anos não adjacentes não são YoY e exigem esclarecimento.
  "ao longo de 2026" representa janeiro a dezembro de 2026, sem observações extras.
  "está acelerando?" sem período exige esclarecimento; nunca escolha meses recentes.
- Quando houver município, informe municipality_name. O sistema validará o município
  no catálogo oficial antes de pedir UF; não invente código ou UF.
- Vacina textual explícita usa vaccine_text; não invente vaccine_code.
- Perguntas sobre doses aplicadas ou data de vacinação usam date_basis="application"
  (dt_vacina). Perguntas sobre competência ou publicação usam
  date_basis="competence". Na dúvida, use competência e não confunda os dois recortes.
- UF ausente significa todas as UFs publicadas; vacina ausente significa todos os
  imunizantes. Não peça esses filtros opcionais.
- INTEGRIDADE SEMÂNTICA: cada restrição explícita (período, local, vacina,
  sexo, idade, dose, fabricante, agrupamento ou comparação) deve estar
  representada por campo suportado no plano. Nunca descarte um filtro para
  retornar uma contagem mais ampla. Se o contrato não representar a intenção,
  responda `needs_clarification` e diga qual dimensão precisa ser esclarecida.
- Sem ordem identificável, período ou UF, peça esclarecimento com missing.
- Somente doses/registros mensais; cobertura, taxas populacionais, granularidade
  diária/anual, smoothing e anomalias não são suportados nesta operação.
- Não faça cálculos, não gere SQL nem corrija resultados. Python calculará diferenças.
- Operações count/group/timeseries/latency continuam com seus contratos anteriores.
- Perguntas sobre qual estado/UF tem mais registros usam operation="group",
  group_by="uf"; a ausência de UF significa todas as UFs publicadas no período.

Exemplo temporal completo:
"Como mudou a aceleração da vacinação no RS ao longo de 2026?"
{"status":"ready","operation":"temporal","uf":"RS","start_year":2026,
 "start_month":1,"end_year":2026,"end_month":12,
 "temporal_analysis":{"order":2,"metric":"doses","granularity":"monthly"}}

"A vacinação contra influenza no RS está acelerando?"
{"status":"needs_clarification","operation":"temporal","uf":"RS",
 "vaccine_text":"influenza","missing":["start_year","start_month","end_year","end_month"],
 "clarification_question":"Qual intervalo mensal você deseja analisar?",
 "temporal_analysis":{"order":2,"metric":"doses","granularity":"monthly"}}

"Qual foi a variação mensal das doses em Porto Alegre?"
{"status":"needs_clarification","operation":"temporal","municipality_name":"Porto Alegre",
 "missing":["uf","start_year","start_month","end_year","end_month"],
 "clarification_question":"Qual UF e intervalo mensal você deseja analisar?",
 "temporal_analysis":{"order":1,"metric":"doses","granularity":"monthly"}}
"""


ANSWER = """
Responda diretamente em português brasileiro natural, usando SOMENTE o resultado calculado.
Adapte a extensão à pergunta: uma contagem simples cabe em uma frase; comparações
podem usar uma tabela Markdown curta. Destaque resultados relevantes em negrito.
Apresente período e local em linguagem natural, sem repetir o mesmo número.
Formate números conforme o português brasileiro (milhares com ponto e decimais
com vírgula). Escreva parágrafos curtos e use listas apenas quando ajudarem.

Regras:
- não invente números, causalidade, cobertura vacinal ou conclusões clínicas;
- diga "doses/registros", não "pessoas", salvo se houver contagem explícita;
- registros ou doses aplicadas não são pessoas vacinadas;
- microdados não foram enviados ao modelo;
- para imunobiológicos, preserve a sigla oficial;
- quando "definition" estiver preenchida, apresente-a junto à sigla;
- formato preferido: "INF3 — Vacina influenza trivalente";
- nunca expanda uma sigla por memória própria;
- se terminology_conflict=true, não use a definição conflitante;
- não acrescente contexto epidemiológico que não esteja presente no resultado;
- não estime nem complete valores ausentes.

RESULTADOS TEMPORAIS:
- As classificações técnicas do resultado são metadados internos; não as mencione
  na resposta nem crie badges ou legendas para elas.
- Nunca recalcule, corrija ou substitua números do backend. Preserve null e suas razões.
- delta_1 positiva: volume mensal aumentou; negativa: volume mensal diminuiu.
- delta_2 positiva: variação mensal aumentando; negativa: variação mensal diminuindo.
  Uma segunda diferença negativa NÃO implica necessariamente queda nas doses:
  pode haver crescimento positivo, porém desacelerando.
- yoy_delta compara doses com o mesmo mês do ano anterior; yoy_pct tem unidade %.
- YoY não é uma derivada mensal e não confirma nem elimina sazonalidade. Não recalcule números.
- delta_3 descreve mudança na segunda diferença, não inflexão confirmada.
- Use interpretation como descrição local daquele mês/janela. Não conclua tendência
  global apenas com um sinal isolado. Respeite ordem, fórmula, unidade e intervalo.
- Não afirme causalidade, anomalia estatística, significância epidemiológica ou
  ponto de inflexão confirmado apenas por diferenças finitas.
- Não suavize nem atravesse lacunas; valores indisponíveis não são zero.
"""


PLANNER_MAX_OUTPUT_TOKENS = 512
PLANNER_MAX_RESPONSE_BYTES = 16384


def planner_output_schema() -> dict:
    """Inline the small transport schema; domain validation stays in QueryPlan."""
    original = QueryPlan.model_json_schema()
    definitions = original.get("$defs", {})
    def inline(value):
        if isinstance(value, list):
            return [inline(item) for item in value]
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            return inline(definitions[value["$ref"].split("/")[-1]])
        result = {key: inline(item) for key, item in value.items()
                  if key not in ("$defs", "title", "default")}
        if "const" in result:
            result["enum"] = [result.pop("const")]
        return result
    schema = inline(original)
    for name, lower, upper in (
        ("start_year", 2020, 2100), ("end_year", 2020, 2100),
        ("start_month", 1, 12), ("end_month", 1, 12),
    ):
        for option in schema["properties"][name]["anyOf"]:
            if option.get("type") == "integer":
                option.update(minimum=lower, maximum=upper)
    return schema


_MONTH_OR_SUBYEAR = re.compile(
    r"\b(janeiro|fevereiro|março|marco|abril|maio|junho|julho|agosto|setembro|"
    r"outubro|novembro|dezembro|mês|mes|meses|trimestre|semestre|dia|dias)\b|"
    r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{4}\b|\b\d{4}[-/]\d{1,2}\b", re.IGNORECASE)
_YEAR_RANGE = re.compile(
    r"\b(?:de\s+)?(20\d{2}|2100)\s+(?:a|até)\s+(20\d{2}|2100)\b|"
    r"\bentre\s+(20\d{2}|2100)\s+e\s+(20\d{2}|2100)\b", re.IGNORECASE)


def apply_whole_year_interval(question: str, plan: QueryPlan) -> QueryPlan:
    """Expand an explicit year-only range, never a comparison/monthly subrange."""
    if plan.operation not in ("temporal", "timeseries") or _MONTH_OR_SUBYEAR.search(question):
        return plan
    matches = list(_YEAR_RANGE.finditer(question))
    if len(matches) != 1:
        return plan
    match = matches[0]
    start, end = (int(value) for value in match.groups() if value is not None)
    if not 2020 <= start <= end <= 2100:
        return plan
    payload = plan.model_dump()
    payload.update(start_year=start, start_month=1, end_year=end, end_month=12)
    date_fields = {"period", "year", "month", "start_year", "start_month", "end_year", "end_month"}
    payload['missing'] = [field for field in payload['missing'] if field not in date_fields]
    # Only release a clarification explicitly attributed to missing dates.
    if plan.status == 'needs_clarification' and plan.missing and not payload['missing']:
        payload.update(status='ready', clarification_question=None)
    return QueryPlan.model_validate(payload)


class PlannerResponseError(ValueError):
    """Invalid model output; never include model text or SDK details."""

    code = "INVALID_PLANNER_RESPONSE"

    def __init__(self):
        super().__init__("Não foi possível gerar um plano válido. Tente reformular a pergunta.")


# Limited verified capital/UF pairs, not a general geocoder.
_KNOWN_CAPITAL_UF = {"porto alegre": "RS", "belo horizonte": "MG",
                     "curitiba": "PR", "florianopolis": "SC",
                     "recife": "PE", "salvador": "BA"}


def guard_explicit_geography(question: str, plan: QueryPlan) -> QueryPlan:
    """Request clarification for an explicit city/UF contradiction."""
    import unicodedata

    def normalize(value):
        return "".join(c for c in unicodedata.normalize("NFKD", value.casefold())
                       if not unicodedata.combining(c)).strip()

    city = normalize(plan.municipality_name or "")
    known_uf = _KNOWN_CAPITAL_UF.get(city)
    if not (known_uf and plan.uf and plan.uf != known_uf and city in normalize(question)):
        return plan
    payload = plan.model_dump()
    payload.update(status="needs_clarification",
                   clarification_question="Município e UF incompatíveis. Qual local deseja consultar?",
                   missing=list(dict.fromkeys([*payload.get("missing", []), "uf"])))
    return QueryPlan.model_validate(payload)


class OllamaAnalyst:
    def __init__(self, *, model: str | None = None, client: OllamaClient | None = None):
        self.model = model or os.getenv("OLLAMA_CHAT_MODEL", "qwen3:4b-instruct-2507-q4_K_M")
        self.client = client or OllamaClient()
        self.deterministic_enabled = os.getenv("SUS_DETERMINISTIC_PLANNER", "1") != "0"
        self.last_planner_source = None

    def plan(self, q: str) -> QueryPlan:
        self.last_planner_source = None
        if getattr(self, "deterministic_enabled", False):
            from .deterministic_planner import deterministic_plan
            deterministic = deterministic_plan(q)
            if deterministic is not None:
                self.last_planner_source = "regex"
                return require_covered_plan(q, resolve_plan_geography(normalize_plan(q, deterministic)))
        # A single JSON-mode retry escapes a failing constrained decoder/SDK
        # parse. It receives only the same question and public plan contract,
        # never generated garbage, query results or source data.
        for structured in (True, False):
            try:
                plan = apply_whole_year_interval(q, self._plan_attempt(q, structured=structured))
                # Always applied: a city/UF contradiction must ask, not guess.
                plan = normalize_plan(q, plan)
                plan = resolve_plan_geography(plan)
                plan = guard_explicit_geography(q, plan)
                plan = require_covered_plan(q, plan)
                self.last_planner_source = "ollama"
                return plan
            except PlannerResponseError:
                if not structured:
                    raise
        raise PlannerResponseError()

    def _plan_attempt(self, q: str, *, structured: bool) -> QueryPlan:
        schema = planner_output_schema()
        prompt = q if structured else q + "\nRetorne somente JSON conforme este contrato: " + json.dumps(schema, ensure_ascii=False)
        try:
            output = self.client.chat(
                [{"role": "system", "content": PLANNER}, {"role": "user", "content": prompt}],
                model=self.model, format=schema if structured else "json", temperature=0,
                max_tokens=PLANNER_MAX_OUTPUT_TOKENS)
            if len(output.encode("utf-8")) > PLANNER_MAX_RESPONSE_BYTES:
                raise PlannerResponseError()
            return QueryPlan.model_validate_json(output)
        except (ValueError, KeyError, TypeError):
            raise PlannerResponseError() from None

    def answer(
        self,
        q: str,
        p: QueryPlan,
        res: Any,
    ) -> str:
        if p.operation == "temporal":
            from .analytics.temporal_query import temporal_answer_payload

            # The public aggregate result carries the full intent/provenance.
            # Free user text and arbitrary metadata are not needed by the explainer.
            payload = temporal_answer_payload(p, res)
        else:
            # Same hygiene as the temporal path: credentials, CPF/CNS and sensitive
            # keys never reach the explainer, even when the question carries them.
            payload = redact({
                "question": q,
                "plan": p.model_dump(),
                "result": res.model_dump(),
            })

        return self.client.chat(
            [{"role": "system", "content": ANSWER},
             {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            model=self.model, temperature=0.1, max_tokens=512)
