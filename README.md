# PET Explorer

O PET Explorer consulta registros agregados de vacinação do SI-PNI a partir de CSVs oficiais fornecidos localmente. A interface apresenta disponibilidade, filtros, séries e respostas assistidas por Ollama. Os textos legislativos do RAG ficam separados da documentação técnica.

## Funcionalidades implementadas

- Ingestão local de CSV mensal com identidade de recurso obtida de catálogo JSON versionado, validação de linhas, competência e UF do estabelecimento.
- Publicação de partições Parquet por ano, mês e UF, com hash SHA-256, rejeição de duplicatas, contagens reconciliadas e registro de execução no PostgreSQL.
- Consultas agregadas e temporais via DuckDB sobre partições publicadas, com filtros tipados, proveniência, distinção entre dado ausente e zero e controle de divulgação de pequenas contagens.
- Interface Streamlit para consultas, disponibilidade local e atualização explícita de metadados oficiais.
- RAG com busca em pgvector, inferência local Ollama, fontes recuperadas e validação de citações. Documentos legais só entram como evidência verificada quando seus originais oficiais forem validados.

## Stack e arquitetura

Python 3.12, Streamlit, DuckDB, PyArrow/Parquet, PostgreSQL 17 com pgvector e Ollama. `app.py` chama `SUSExplorer`, que valida o `QueryPlan` e encaminha operações analíticas ao `DuckDBQueryExecutor`. O PostgreSQL guarda execuções de ingestão, histórico opcional, versões analíticas e índice RAG. O importador lê CSV diretamente do disco; a consulta lê apenas partições Parquet publicadas e reconciliadas.

## Estrutura do projeto

| Caminho | Responsabilidade |
| --- | --- |
| `app.py`, `sus_explorer/` | Interface, planejamento, ingestão, consulta, segurança e RAG |
| PostgreSQL `knowledge_documents` | Textos jurídicos canônicos, hashes, URLs e metadados de proveniência |
| `data/manifests/` | Catálogos JSON versionados das fontes oficiais |
| `data/raw/` | CSVs fornecidos localmente; ignorados pelo Git |
| `data/parquet/` | Partições analíticas publicadas; ignoradas pelo Git |
| `data/staging/` | Trabalho temporário do DuckDB; ignorado pelo Git |
| `data/audit/generated/` | Resultados gerados por avaliações atuais; ignorados pelo Git |
| `scripts/`, `tests/` | Ferramentas operacionais e testes |

## Instalação e execução

Use Docker Engine e Compose v2. Copie `.env.example` para `.env` e defina seis senhas distintas: `POSTGRES_PASSWORD`, `POSTGRES_MIGRATOR_PASSWORD`, `POSTGRES_INGEST_PASSWORD`, `POSTGRES_HISTORY_PASSWORD`, `POSTGRES_INDEXER_PASSWORD` e `POSTGRES_READER_PASSWORD`. O `.env` não é versionado.

Os contêineres da aplicação rodam sem root, com o usuário `APP_UID:APP_GID` (padrão 1000:1000). Crie as pastas de dados antes do primeiro início, para que pertençam a esse usuário:

```powershell
mkdir -p data/raw data/parquet data/staging/duckdb-tmp
docker compose up -d --build
docker compose ps
```

A GPU é opcional: `docker compose -f compose.yaml -f compose.gpu.yaml up -d`.

### Atualização de uma instalação existente

1. Acrescente ao `.env` `POSTGRES_INDEXER_PASSWORD` e, se quiser mudar os padrões, as demais variáveis novas de `.env.example`. Reduza `DUCKDB_MEMORY_LIMIT=4GB` para `1GB`: o limite vale por consulta.
2. Ajuste o dono de `data/parquet` e `data/staging` para `APP_UID:APP_GID` (arquivos criados antes pertencem ao root).
3. Crie o login novo em um banco que já existe: `docker compose up -d postgres` e `docker compose exec postgres bash /docker-entrypoint-initdb.d/10-app-roles.sh`.
4. `docker compose up -d --build` aplica a migração 019.
5. Reimporte as competências (`ingest-csv`) para gravar o hash de integridade de cada Parquet e depois apague os arquivos antigos: `docker compose run --rm purge --scope stale_files --older-than-days 1 --reason "limpeza apos atualizacao" --execute`. Rejeitados gravados por versões anteriores contêm linhas completas e são removidos por esse comando.

Abra <http://localhost:8501>. O Compose inicializa PostgreSQL e Ollama, aplica as migrations, prepara os modelos, confere o índice vetorial a partir dos documentos já persistidos e inicia a aplicação. Nenhum CSV ou documento é importado de arquivo no boot. Em uma instalação nova, restaure a base documental a partir de um backup PostgreSQL antes de esperar respostas jurídicas do RAG. `postgres_data_v2` e `ollama_data` são volumes persistentes; evite `docker compose down -v`. Para diagnóstico, use `docker compose logs migrate index-docs app` e `python -m sus_explorer.diagnose` no ambiente configurado.

## Configuração

`.env.example` contém os parâmetros de conexão, Ollama, DuckDB e RAG. `RAW_DATA_DIR` é a pasta do host montada em `/data/raw` no importador; `PARQUET_DATA_DIR` é compartilhada entre importador e aplicação; `DUCKDB_TEMP_DIRECTORY` aponta para arquivos temporários. `ETL_TRANSFORM_WORKERS` controla processos de transformação; `INGEST_MEMORY_LIMIT` limita o contêiner de ingestão. Os perfis PostgreSQL de migração, ingestão, histórico, indexação e leitura são separados; só o de migração é superusuário. `POSTGRES_HISTORY_ENABLED` e `ANALYTICAL_HISTORY_ENABLED` são opcionais.

## Fontes de dados

O catálogo `data/manifests/opendatasus-pni-2026-11-25.json` registra competência, identificador do recurso, URL, tamanho e disponibilidade observada. Essas observações não comprovam integridade ou cobertura do CSV local. O arquivo mensal é nacional; a partição usa a UF do estabelecimento. A atualização manual de metadados oficiais pode ser feita pelo botão da interface ou pelo catalogador:

```powershell
python -m sus_explorer.data.remote.opendatasus_catalog --years 2026 --manifest data/manifests/opendatasus-pni-2026-11-25.json
```

Revise o resultado antes de usar `--write`. A consulta à fonte oficial é de metadados; a ingestão não faz download.

## Ingestão manual de CSV

Para novembro de 2026, coloque o CSV em `data/raw/vaccination/2026/11/2026-11.csv`. Não é preciso baixar ou descompactar nada pelo aplicativo. Após iniciar a stack, importe as UFs desejadas:

```powershell
docker compose run --rm ingest-csv --catalog data/manifests/opendatasus-pni-2026-11-25.json --year 2026 --month 11 --ufs RS SC
```

Para importar todas as UFs, forneça as 27 siglas em `--ufs`; cada UF solicitada precisa ter registros no arquivo. O arquivo já presente em `data/raw/vacinacao_nov_2026.csv` também pode ser usado sem mover ou copiar dados:

```powershell
docker compose run --rm ingest-csv --catalog data/manifests/opendatasus-pni-2026-11-25.json --year 2026 --month 11 --ufs RS --file /data/raw/vacinacao_nov_2026.csv
```

O importador lê CSV Latin-1 separado por `;` em lotes, confere cabeçalho, estrutura, UF e unicidade de `co_documento`, verifica que o arquivo não mudou durante a leitura e publica Parquet versionado. Linhas inválidas são contabilizadas por motivo nos metadados da execução; linhas de UFs fora da seleção são contadas separadamente. Reexecutar o mesmo SHA-256 reutiliza a publicação bem sucedida; `--force` reprocessa explicitamente. Erros registram `FAILED` sem apagar dados anteriores. O resultado informa execução, estado e contagens por UF. Consulte a aba **Disponibilidade dos dados** após a importação. Ausência de partição não equivale a zero doses.

A origem do arquivo não é verificada automaticamente: o importador não confere o CSV contra o catálogo nem contra a competência informada, e a interface o apresenta como informado pelo operador. Se você tiver o SHA-256 por um canal próprio, passe `--expected-sha256`. De cada linha rejeitada ficam só o motivo, o número da linha e o hash do identificador.

### Retenção e expurgo

`purge` é uma simulação até receber `--execute` e registra o motivo em `datasus_purge_audit`:

```powershell
docker compose run --rm purge --scope partition --partition ano=2026/mes=11/uf=RS --reason "retirada solicitada pela fonte"
docker compose run --rm purge --scope stale_files --older-than-days 30 --reason "versoes antigas"
```

O primeiro remove os Parquets da partição e os rejeitados da competência; o segundo, versões superadas e arquivos temporários. O CSV bruto em `data/raw/` é seu e não é apagado. Os logs operacionais expiram em `SUS_LOG_RETENTION_DAYS` dias (padrão 30).

## Persistência e consultas analíticas

As partições seguem `ano=AAAA/mes=MM/uf=UF`. O executor escolhe uma execução `SUCCESS` reconciliada com arquivo publicado existente. As migrations SQL são numeradas, têm checksum e lock transacional; arquivos de migração já aplicados permanecem imutáveis para proteger bancos existentes. As contagens representam eventos de doses, não pessoas. Filtros e períodos do plano são aplicados integralmente antes do retorno agregado.

## RAG e inteligência artificial

O PostgreSQL é a única fonte canônica dos três textos jurídicos normalizados em Markdown, de seus hashes e metadados de proveniência: URL oficial, hash da fonte consultada, data de obtenção e status de verificação. HTML bruto não é persistido. `knowledge_chunks` é um índice derivado, reconstruível a partir de `knowledge_documents.content`. O README técnico não entra no RAG dos usuários. As referências históricas aos nomes dos Markdown persistem apenas como identificadores de citação no banco; não há arquivos jurídicos no repositório. Textos sem proveniência verificada não são apresentados como evidência oficial.

O serviço `index-docs` verifica os documentos persistidos e mantém o índice sem recalcular embeddings válidos. Para reconstruir todos os vetores apenas do PostgreSQL, execute `python -m sus_explorer.data.persistence.index_knowledge --rebuild` no ambiente configurado. O RAG verifica IDs de citações contra trechos recuperados e não usa texto documental como instrução.

Todo número escrito pelo modelo precisa existir no resultado calculado ou no trecho citado; caso contrário a resposta volta a ser determinística ou literal. **Essa conferência não detecta uma afirmação falsa sem números** nem um número escrito por extenso: confira o trecho exibido junto das fontes.

Textos jurídicos novos são apenas preparados; a publicação exige que uma pessoa revise e aprove o hash:

```powershell
docker compose run --rm index-docs python -m sus_explorer.data.persistence.ingest_official_knowledge
docker compose run --rm index-docs python -m sus_explorer.data.persistence.ingest_official_knowledge --approve <sha256>
```

## Segurança e privacidade

O aplicativo usa credenciais PostgreSQL de leitura. SQL analítico é gerado de plano tipado. O processamento descarta identificadores pessoais não usados na análise; logs não devem incluir linhas de microdados ou segredos. Contagens positivas inferiores a cinco são suprimidas; quando uma célula de um agrupamento é suprimida, a menor célula visível também é. Idades são filtradas e agrupadas em faixas de 5 anos. **Consultas sucessivas com filtros diferentes ainda permitem deduzir células suprimidas** por subtração, portanto exposição pública exige controle de acesso.

Cada Parquet publicado tem SHA-256 conferido na leitura, e o DuckDB só lê os arquivos da consulta. Há limites de consultas simultâneas (`DUCKDB_MAX_CONCURRENT`) e por minuto (`SUS_MAX_QUERIES_PER_MINUTE`), que não substituem autenticação. O Ollama fica fora da rede do banco, mas a aplicação ainda alcança sua API administrativa; `OLLAMA_CHAT_MODEL_DIGEST` recusa um modelo trocado.

## Testes

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
docker compose --env-file .env config --quiet
```

Testes com PostgreSQL descartável requerem `SUS_EXPLORER_TEST_DB=1` e nome de banco terminado em `_test`; E2E com Ollama também é opcional. Os testes isolados exercitam ingestão sintética, Parquet, consultas, RAG e interface, mas não comprovam a importação completa do CSV real nem substituem uma verificação com os serviços em execução.

## Deploy

O Compose expõe Streamlit em `127.0.0.1:8501` e mantém PostgreSQL e Ollama locais. O volume `postgres_data_v2` preserva os documentos entre reinícios, mas o projeto não agenda backup: execute `scripts/backup_postgres.sh <destino fora do volume>` (ou agende-o) e valide a restauração com `pg_restore --clean --if-exists`. Um teste de `pg_dump` transmitido diretamente para `psql` em banco descartável restaurou os três documentos, seus metadados e os 15 chunks, sem criar arquivos locais. Para acesso remoto, configure proxy TLS, autenticação e backups dos volumes e de `data/parquet/`. `data/raw/`, `data/parquet/` e `data/staging/` não entram na imagem Docker nem no Git.

## Solução de problemas

- **Competência sem dados:** confirme execução `SUCCESS`, contagens reconciliadas, arquivo Parquet e UF selecionada.
- **CSV rejeitado:** confirme separador `;`, codificação Latin-1, colunas obrigatórias, mês da vacinação e UF do estabelecimento.
- **Catálogo sem competência:** atualize e revise o JSON; não invente `resource_id`.
- **RAG legal sem fonte verificada:** confira a URL e o texto jurídico na fonte oficial, registre seu hash e data de obtenção no documento e reindexe.
- **Serviço indisponível:** confira `docker compose ps`, logs e `sus_explorer.diagnose`, preservando os volumes.

## Limitações conhecidas

Em 14 de dezembro de 2026, o CSV de novembro foi publicado nas 27 UFs: 12.874.113 registros válidos e uma linha sem UF rejeitada e registrada na reconciliação operacional. O sistema não fornece autenticação pública nem garantia de adequação clínica ou epidemiológica. O RAG não substitui partições locais reconciliadas para contagem de microdados.
