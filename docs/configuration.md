# Configuração

Use `.env.example` como contrato. `.env` é ignorado pelo Git.

## Grupos principais

| Grupo | Variáveis principais | Regra |
| --- | --- | --- |
| Ollama | `OLLAMA_BASE_URL`, `OLLAMA_CHAT_MODEL`, `OLLAMA_EMBEDDING_MODEL`, timeouts, `OLLAMA_MAX_OUTPUT_TOKENS` | O limite de saída padrão é 512 tokens; endpoint remoto exige opt-in e HTTPS |
| RAG | `RAG_EMBEDDING_DIM`, `RAG_TOP_K`, `RAG_MIN_SIMILARITY`, limites de chunk/contexto | Dimensão deve corresponder ao índice |
| PostgreSQL | host, porta, banco, schema, SSL e timeouts | Serviço remoto exige TLS `require` ou mais forte |
| Papéis | credenciais `MIGRATOR`, `INGEST`, `HISTORY`, `READER` | Ative `POSTGRES_REQUIRE_PROFILES=1` após configurar todos |
| Históricos | `POSTGRES_HISTORY_ENABLED`, `ANALYTICAL_HISTORY_ENABLED`, chave | Desligados por padrão; chave fica fora do Git |
| API DEMAS | `SUS_EXPLORER_DATA_PROVIDER`, `OPEN_DATA_SUS_API_BASE_URL`, `OPEN_DATA_SUS_API_PAGE_SIZE`, `OPEN_DATA_SUS_API_MAX_PAGES`, `OPEN_DATA_SUS_API_TIMEOUT_SECONDS` | `auto` tenta PostgreSQL reconciliado e depois DEMAS; URL é restrita ao domínio oficial e páginas incompletas falham sem resultado |
| Aquisição | `ACQUISITION_STAGING_DIR`, `ACQUISITION_POLL_SECONDS`, `ACQUISITION_LEASE_SECONDS`, `ACQUISITION_MAX_CONCURRENT_JOBS`, `ACQUISITION_MIN_FREE_GIB`, `ACQUISITION_DELETE_STAGING_AFTER_SUCCESS` | Worker separado usa o perfil `INGEST`; prefira staging em unidade externa. O lease deve cobrir uma transação de lote; o padrão é 900 s. A concorrência suportada é 1 para não multiplicar I/O de ZIPs nacionais, e só há download após autorização e estimativa na interface |

## Diagnóstico

```bash
python -m sus_explorer.diagnose \
  --temporary-gib <maior-zip-mensal-medido> \
  --postgres-gib <tabelas-extrapoladas-de-amostra> \
  --indexes-gib <indices-extrapolados-de-amostra> \
  --wal-gib <pico-medido-com-margem> \
  --margin-gib <margem-operacional-planejada>
```

Os valores são entradas do operador, baseadas em medições ou planejamento da infraestrutura. O comando não transforma o volume total dos 83 ZIPs em requisito temporário: o pipeline incremental conserva apenas uma competência no staging. PostgreSQL, índices e WAL são permanentes ou operacionais e precisam de orçamento próprio.

O diagnóstico é somente leitura. Ele verifica Python, dependências, presença do `.env`, espaço livre, conexão PostgreSQL, pgvector, migrations, Ollama, modelos e dimensão do embedding.
