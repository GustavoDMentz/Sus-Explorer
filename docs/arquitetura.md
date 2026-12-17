# Arquitetura do SUS Explorer

Guia para quem vai manter o código. As decisões e seus motivos estão em [adr/](adr/README.md); a operação, no [README](../README.md).

## Componentes

| Serviço (Compose) | Papel | Rede | Banco |
|---|---|---|---|
| `app` | Interface Streamlit e serviço de consultas | `edge`, `db`, `inference_front` | leitura |
| `model-gateway` | Única ponte para o Ollama: só chat e embeddings dos modelos fixados por digest | `inference_front`, `inference_back` | — |
| `ollama` | Modelos locais | `inference_back`, `egress` | — |
| `postgres` | Metadados de ingestão, histórico, RAG (pgvector) | `db` | — |
| `acquire` | Baixa e confere o arquivo oficial do mês | `egress` | — |
| `ingest-csv` | Publica Parquet a partir do CSV conferido | `db` | ingestão |
| `index-docs` | Índice vetorial do RAG | `db`, `inference_front` | indexação |
| `migrate`, `purge` | Migrações e expurgo | `db` | migração |

Os microdados ficam em Parquet (`data/parquet/ano=AAAA/mes=MM/uf=UF/`); o PostgreSQL guarda só o registro de cada publicação. Cada perfil do banco faz só o que seu serviço precisa.

## Caminho de uma pergunta

```
pergunta (chat)              filtros (formulário)
      │                              │
 _clean_question                     │ structured_query.build_plan
      │                              │
 _route: intenção (documental, analítica, híbrida) e escopo
      │
 documental ──► rag.answer_with_context: o modelo escolhe trechos; o código confere
      │         que são frases inteiras e literais da fonte (ADR-0004)
 analítica
      │
 _plan: deterministic_planner ──► llm (QueryPlan em JSON) ──► semantic_normalizer
      │   ──► planner_coverage.fill_explicit_slots ──► planner_coverage.require_covered_plan
      │   (a consulta por filtros pula esta etapa: o plano já vem completo, ADR-0005)
      │
 _answer_analytic: duckdb_executor ──► disclosure (supressão e ruído) ──► answer_format
```

- **`QueryPlan`** (`schemas.py`) é o contrato entre a interpretação e o cálculo. Campos desconhecidos são recusados; intervalos de meses incompletos ou incoerentes também.
- **O modelo nunca escreve número nem texto exibido.** Ele só propõe o plano (e, no RAG, quais trechos citar).
- **`planner_coverage`** confere o plano contra a pergunta nos dois sentidos: filtro esquecido e filtro inventado. Diante de dúvida, pede esclarecimento.
- **Vocabulário** (estados, meses, normalização de texto) existe só em `lexicon.py`; um teste impede cópias.
- **`SUSExplorer.ask`** devolve um `AskResponse` (TypedDict); a interface lê só esses campos.

## Dados: da fonte à consulta

1. `acquire` baixa o ZIP da URL do catálogo, retoma downloads, exige tamanho e ETag do catálogo e extrai o CSV.
2. `ingest_parquet` lê o CSV em lotes, valida e projeta cada linha (`immunization_transform.project`), grava só as colunas permitidas (`payload_policy`) e trata campo vazio como ausente.
3. `PartitionWriter.publish` escreve em `.work/`, recusa identificadores duplicados, publica com `os.replace` e registra o SHA-256 e a assinatura do arquivo. A consulta só enxerga publicações `SUCCESS` reconciliadas.
4. `parquet_store.published_path` aceita um arquivo só se o hash conferir; com a mesma assinatura do momento do hash, não relê o arquivo.
5. `duckdb_executor` lê só as partições do recorte, sem extensões nem acesso externo, com limite de tempo, memória e consultas simultâneas.

`availability` compara o que foi importado com o catálogo oficial e avisa quando o arquivo oficial mudou depois da importação.

## Modelo de privacidade

Ameaça considerada: qualquer usuário, com quantas sessões quiser, que vê só agregados e quer a contagem exata de uma célula com 1 a 4 registros.

- **Supressão:** contagens abaixo de `k` (padrão 5) não aparecem; num agrupamento, a menor célula visível também é ocultada (supressão complementar).
- **Ruído:** cada contagem exibida recebe um ruído de −2 a +2, função da soma das chaves dos registros contados. A chave de cada registro é `HMAC-SHA256(segredo, co_documento)`, com um segredo aleatório criado pela primeira importação em `data/parquet/.cell_key_secret` (permissão 600, nunca sobrescrito): a mesma consulta dá sempre o mesmo valor, reimportar reproduz os números divulgados, e sem o segredo as chaves não são previsíveis a partir dos identificadores públicos.
- **Idade:** só em faixas predefinidas (5 anos, décadas, 20–59, 60+, 80+).
- **Limite conhecido:** não é privacidade diferencial formal. A média de muitos pares de consultas diferentes pode estimar uma célula pequena (achado SUS-09, parcial).

Testes: `test_disclosure_contract.py` fixa o contrato exato; `test_disclosure_attacks.py` tenta ataques de diferenciação.

## Testes

| Pasta | Escopo |
|---|---|
| `tests/unit`, `tests/*.py` | Sem serviços. Inclui executor com Parquet sintético, servidor HTTP falso para a aquisição e SIGKILL na ingestão |
| `tests/integration` | PostgreSQL descartável (`SUS_EXPLORER_TEST_DB=1`, banco terminado em `_test`) |
| `tests/e2e` | Ollama real (opcional) |

Correções de defeito começam por um teste que falha no código antigo.

## Onde mexer para…

- **Uma nova pergunta suportada:** `QueryPlan` → `duckdb_executor` → `planner_coverage` (para não recusar nem aceitar errado) → `answer_format` → teste.
- **Uma nova coluna da fonte:** `payload_policy` (lista permitida) e, se for dimensão, `GROUP` em `duckdb_executor`.
- **Outra base do SUS:** hoje o código é específico do SI-PNI (achado SW-11); exige decisão e ADR antes.
