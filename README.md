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

O caminho de uma pergunta, o ciclo dos dados e o modelo de privacidade estão em [docs/arquitetura.md](docs/arquitetura.md). As decisões de arquitetura, com a evidência e o que cada uma custou, estão em [docs/adr](docs/adr/README.md). Mudanças estruturais novas trazem um ADR no próprio PR; os combinados de revisão e publicação estão em [CONTRIBUTING.md](CONTRIBUTING.md).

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

Requisitos: Docker Engine e Compose v2, e cerca de 10 GiB livres por competência nacional durante a importação. No Windows, use o WSL. Uma instalação nova, do zero até a primeira resposta:

```bash
scripts/setup.sh
```

O script cria o `.env` com seis senhas e o `SUS_CELL_KEY_SECRET` aleatórios (permissão 600; nunca sobrescreve um `.env` existente) e as pastas `data/raw`, `data/parquet` e `data/staging/duckdb-tmp`, que pertencem ao seu usuário, o mesmo que roda os contêineres (`APP_UID:APP_GID`). Guarde uma cópia do `.env` junto dos backups. Depois, suba os serviços:

```bash
docker compose up -d --build
```

Importe a competência mais recente do catálogo (baixa, confere e publica as 27 UFs; veja Aquisição assistida):

```bash
scripts/acquire_month.sh 2026 11
```

Para as respostas jurídicas do RAG, prepare os três textos oficiais (Constituição, Leis 8.080 e 8.142) a partir das URLs da Câmara e aprove cada um pelo hash exibido (ver RAG e inteligência artificial). Com um backup PostgreSQL, a restauração também serve.

A GPU é opcional: `docker compose -f compose.yaml -f compose.gpu.yaml up -d`.

### Atualização de uma instalação existente

O que muda em cada versão, e o que fazer, está em [CHANGELOG.md](CHANGELOG.md).

As migrações só andam para frente. Antes de atualizar, faça um backup (`scripts/backup_postgres.sh <destino>`); para voltar, restaure-o e use a versão anterior do código.

Desta versão em diante: acrescente `SUS_CELL_KEY_SECRET` ao `.env` antes de importar. A chave de ruído de cada registro passa a derivar desse segredo, e reimportar um mês reproduz os mesmos números; partições publicadas antes continuam válidas, mas mudam até ±2 na primeira reimportação. Guarde o segredo junto dos backups: sem ele, uma reimportação gera números diferentes dos divulgados.

1. Acrescente ao `.env` `POSTGRES_INDEXER_PASSWORD` e, se quiser mudar os padrões, as demais variáveis novas de `.env.example`. Reduza `DUCKDB_MEMORY_LIMIT=4GB` para `1GB`: o limite vale por consulta.
2. Ajuste o dono de `data/parquet` e `data/staging` para `APP_UID:APP_GID` (arquivos criados antes pertencem ao root).
3. Crie o login novo em um banco que já existe: `docker compose up -d postgres` e `docker compose exec postgres bash /docker-entrypoint-initdb.d/10-app-roles.sh`.
4. `docker compose up -d --build` aplica as migrações pendentes. A 020 remove as tabelas da fase PostgreSQL analítica (ADR-0001) quando estão vazias; se o seu banco tiver linhas dessa fase, elas ficam e o log do `migrate` avisa.
5. Reimporte todas as competências (`ingest-csv --force`). Partições publicadas antes desta versão são recusadas: não têm hash de integridade nem a chave de célula usada na proteção de privacidade, e um hash calculado agora não provaria nada sobre o passado. `python -m sus_explorer.data.persistence.integrity_report` lista o que falta reimportar. Depois apague os arquivos antigos: `docker compose run --rm purge --scope stale_files --older-than-days 1 --reason "limpeza apos atualizacao" --execute`. Rejeitados gravados por versões anteriores contêm linhas completas e são removidos por esse comando.

Abra <http://localhost:8501>. O Compose inicializa PostgreSQL e Ollama, aplica as migrations, prepara os modelos, confere o índice vetorial a partir dos documentos já persistidos e inicia a aplicação. Nenhum CSV ou documento é importado de arquivo no boot. Em uma instalação nova, prepare e aprove os textos jurídicos (ou restaure um backup PostgreSQL) antes de esperar respostas jurídicas do RAG. `postgres_data_v2` e `ollama_data` são volumes persistentes; evite `docker compose down -v`. Para diagnóstico, use `docker compose logs migrate index-docs app` e `python -m sus_explorer.diagnose` no ambiente configurado.

## Configuração

`.env.example` contém os parâmetros de conexão, Ollama, DuckDB e RAG. `RAW_DATA_DIR` é a pasta do host montada em `/data/raw` no importador; `PARQUET_DATA_DIR` é compartilhada entre importador e aplicação; `DUCKDB_TEMP_DIRECTORY` aponta para arquivos temporários. `ETL_TRANSFORM_WORKERS` controla processos de transformação; `INGEST_MEMORY_LIMIT` limita o contêiner de ingestão. Todo serviço tem teto de memória, CPU e processos; `APP_*`, `OLLAMA_*` e `POSTGRES_*` (`_MEMORY_LIMIT`, `_CPUS`) ajustam os principais, e `*_CPUS` não pode passar do número de núcleos da máquina. Os perfis PostgreSQL de migração, ingestão, histórico, indexação e leitura são separados; só o de migração é superusuário. `POSTGRES_HISTORY_ENABLED` e `ANALYTICAL_HISTORY_ENABLED` são opcionais.

## Fontes de dados

O catálogo `data/manifests/opendatasus-pni-2026-11-25.json` registra competência, identificador do recurso, URL, tamanho e disponibilidade observada. Essas observações não comprovam integridade ou cobertura do CSV local. O arquivo mensal é nacional; a partição usa a UF do estabelecimento. A atualização manual de metadados oficiais pode ser feita pelo botão da interface ou pelo catalogador:

```bash
python -m sus_explorer.data.remote.opendatasus_catalog --years 2026 --manifest data/manifests/opendatasus-pni-2026-11-25.json
```

Revise o resultado antes de usar `--write`. A consulta à fonte oficial é de metadados; a ingestão não faz download.

## Aquisição assistida

Um comando baixa o arquivo oficial do mês, confere e importa as 27 UFs:

```bash
scripts/acquire_month.sh 2026 11
```

O serviço `acquire` (só internet, sem banco) baixa o ZIP da URL do catálogo para `data/raw/vaccination/AAAA/MM/`, retoma um download interrompido, recusa o arquivo se tamanho ou ETag diferirem do catálogo e extrai o CSV. Em seguida o `ingest-csv` (só banco) confere que o CSV é o conteúdo do ZIP e publica as partições com origem "metadados oficiais". O CSV extraído é apagado ao final (`--keep-csv` o mantém); o ZIP fica para reimportações. Antes de baixar e de extrair, o espaço livre é conferido. Rodar de novo é seguro. Um mês novo exige o catálogo atualizado (ver Fontes de dados) e uma nova imagem (`docker compose build`). No Windows, rode o script no WSL ou no Git Bash.

## Ingestão manual de CSV

Para novembro de 2026, coloque o CSV em `data/raw/vaccination/2026/11/2026-11.csv`. Não é preciso baixar ou descompactar nada pelo aplicativo. Após iniciar a stack, importe as UFs desejadas:

```bash
docker compose run --rm ingest-csv --catalog data/manifests/opendatasus-pni-2026-11-25.json --year 2026 --month 11 --ufs RS SC
```

Para importar todas as UFs, forneça as 27 siglas em `--ufs`; cada UF solicitada precisa ter registros no arquivo. O arquivo já presente em `data/raw/vacinacao_nov_2026.csv` também pode ser usado sem mover ou copiar dados:

```bash
docker compose run --rm ingest-csv --catalog data/manifests/opendatasus-pni-2026-11-25.json --year 2026 --month 11 --ufs RS --file /data/raw/vacinacao_nov_2026.csv
```

O importador lê CSV Latin-1 separado por `;` em lotes, confere cabeçalho, estrutura, UF e unicidade de `co_documento`, verifica que o arquivo não mudou durante a leitura e publica Parquet versionado. Linhas inválidas são contabilizadas por motivo nos metadados da execução; linhas de UFs fora da seleção são contadas separadamente. Reexecutar o mesmo SHA-256 reutiliza a publicação bem sucedida; `--force` reprocessa explicitamente. Erros registram `FAILED` sem apagar dados anteriores. O resultado informa execução, estado e contagens por UF. Consulte a aba **Disponibilidade dos dados** após a importação. Ausência de partição não equivale a zero doses.

A origem tem três níveis, registrados na execução e mostrados em cada resultado:

| Nível | Como se obtém | O que garante |
|---|---|---|
| Declarada pelo operador | padrão | nada sobre a origem |
| SHA-256 do operador | `--expected-sha256 <hash>` | o CSV é o que o operador conferiu por canal próprio |
| Metadados oficiais | `--source-zip <ZIP baixado da URL do catálogo>` | o ZIP tem o tamanho e o ETag registrados no catálogo, e o CSV é exatamente o seu conteúdo |

O OpenDataSUS não publica checksum nem assinatura. O ETag do S3 é derivado de MD5: a conferência pega troca acidental ou ingênua, não uma colisão deliberada. Linhas com `dt_vacina` posterior à competência são rejeitadas, e um arquivo sem nenhum registro aplicado na competência é recusado. De cada linha rejeitada ficam só o motivo, o número da linha e o hash do identificador.

### Retenção e expurgo

`purge` é uma simulação até receber `--execute` e registra o motivo em `datasus_purge_audit`:

```bash
docker compose run --rm purge --scope partition --partition ano=2026/mes=11/uf=RS --reason "retirada solicitada pela fonte"
docker compose run --rm purge --scope stale_files --older-than-days 30 --reason "versoes antigas"
```

O primeiro remove os Parquets da partição e os rejeitados da competência; o segundo, versões superadas e arquivos temporários. O CSV bruto em `data/raw/` é seu e não é apagado. Os logs operacionais expiram em `SUS_LOG_RETENTION_DAYS` dias (padrão 30).

## Persistência e consultas analíticas

As partições seguem `ano=AAAA/mes=MM/uf=UF`. O executor escolhe uma execução `SUCCESS` reconciliada com arquivo publicado existente. As migrations SQL são numeradas, têm checksum e lock transacional; arquivos de migração já aplicados permanecem imutáveis para proteger bancos existentes. As contagens representam eventos de doses, não pessoas. Filtros e períodos do plano são aplicados integralmente antes do retorno agregado.

## RAG e inteligência artificial

O PostgreSQL é a única fonte canônica dos três textos jurídicos normalizados em Markdown, de seus hashes e metadados de proveniência: URL oficial, hash da fonte consultada, data de obtenção e status de verificação. HTML bruto não é persistido. `knowledge_chunks` é um índice derivado, reconstruível a partir de `knowledge_documents.content`. O README técnico não entra no RAG dos usuários. As referências históricas aos nomes dos Markdown persistem apenas como identificadores de citação no banco; não há arquivos jurídicos no repositório. Textos sem proveniência verificada não são apresentados como evidência oficial.

O serviço `index-docs` verifica os documentos persistidos e mantém o índice sem recalcular embeddings válidos. Para reconstruir todos os vetores apenas do PostgreSQL, execute `python -m sus_explorer.data.persistence.index_knowledge --rebuild` no ambiente configurado. O RAG verifica IDs de citações contra trechos recuperados e não usa texto documental como instrução.

O modelo não escreve texto que chegue ao usuário. Resultados calculados são apresentados por código. Respostas documentais são citações literais de frases inteiras da fonte, conferidas contra o texto armazenado: o modelo só escolhe os trechos. Se a escolha não passa na conferência, aparece o trecho escolhido deterministicamente ou "contexto insuficiente". O planejador continua usando o modelo, mas o plano é conferido contra a pergunta nos dois sentidos (filtros omitidos e inventados); restrições não representáveis, como tipo de dose, lote ou estabelecimento, são informadas como não suportadas.

A **consulta por filtros** (página Explorar) monta o plano direto de campos escolhidos (cálculo, local, meses, vacina, sexo, faixa etária, base de data) e funciona com o Ollama desligado; o resultado passa pela mesma proteção de privacidade e pelo mesmo texto de resposta.

Textos jurídicos novos são apenas preparados; a publicação exige que uma pessoa revise e aprove o hash:

```bash
docker compose run --rm index-docs python -m sus_explorer.data.persistence.ingest_official_knowledge
docker compose run --rm index-docs python -m sus_explorer.data.persistence.ingest_official_knowledge --approve <sha256>
```

## Segurança e privacidade

O aplicativo usa credenciais PostgreSQL de leitura. SQL analítico é gerado de plano tipado. O processamento descarta identificadores pessoais não usados na análise; logs não incluem linhas de microdados nem segredos.

**Acesso.** `SUS_ACCESS_MODE=local` (padrão) serve um usuário nesta máquina e só aceita `SUS_BIND_ADDRESS` de loopback, a mesma variável que publica a porta. `SUS_ACCESS_MODE=network` exige login: aponte `SUS_AUTH_USERS_FILE` para um arquivo fora do Git com linhas `usuario:admin|viewer:hash`, gerando cada hash com `python -m sus_explorer.auth hash-password`. Há bloqueio após falhas, expiração de sessão, limite de sessões, de consultas por usuário e globais, de tempo e de disco por consulta. Só `admin` aciona consultas externas ao catálogo. Para publicar na internet, use ainda um proxy com TLS.

**Divulgação.** Modelo de ameaça: qualquer usuário, com quantas sessões quiser, que só vê agregados e quer a contagem exata de uma célula com 1 a 4 registros. Contagens abaixo de 5 são suprimidas, e nos agrupamentos a menor célula visível também. Toda contagem exibida tem um ruído determinístico de até ±2, fixado pelos registros contados: repetir a consulta dá o mesmo valor, e a diferença entre duas consultas não revela a célula pequena. A idade só é filtrada em faixas predefinidas (5 anos, décadas, 20–59, 60+, 80+). **Não é privacidade diferencial formal**: a média das diferenças de muitos pares de consultas distintos converge. Os limites de consulta reduzem esse esforço; uma garantia formal exige orçamento global de privacidade.

**Integridade.** Cada Parquet tem SHA-256 conferido antes e depois da leitura, e o DuckDB só lê os arquivos da consulta, sem extensões nem acesso externo. A terminologia das vacinas é um snapshot versionado com SHA-256 (`refresh_terminology.py` é o único caminho de atualização, e o commit do arquivo é a publicação); a aplicação não baixa nada em execução.

**Modelos.** A aplicação fala só com o `model-gateway`, que encaminha chat e embeddings dos dois modelos configurados e confere o digest de cada um contra `sus_explorer/models.lock.json`. O Ollama não alcança o banco, e a aplicação não alcança o Ollama. Trocar de modelo exige atualizar o lock.

## Testes

```bash
python -m pytest tests -q
docker compose --env-file .env config --quiet
```

No Windows sem WSL, use `.\.venv\Scripts\python.exe -m pytest tests -q`.

Testes com PostgreSQL descartável requerem `SUS_EXPLORER_TEST_DB=1` e nome de banco terminado em `_test`; E2E com Ollama também é opcional. O CI roda três jobs (testes com PostgreSQL 17, auditoria de dependências e código, e contêineres com isolamento, Trivy e backup). Nenhum teste pode ser pulado; a cobertura de ramos precisa ficar em 80% no pacote e 90% nos módulos de cálculo, privacidade e aquisição; esses módulos passam também pelo `mypy`. O CI roda em Linux; no Windows, use o WSL. `scripts/github_protection.sh --verify` confere se a `master` exige esses checks, inclusive de administradores. Aprovação de outra pessoa não é exigida: quem tem escrita pode publicar por PR ou, depois de os checks ficarem verdes numa branch, com `git push origin <branch>:master`. Os testes isolados exercitam ingestão sintética, Parquet, consultas, RAG e interface, mas não comprovam a importação completa do CSV real nem substituem uma verificação com os serviços em execução.

## Deploy

O Compose expõe só o Streamlit, em `${SUS_BIND_ADDRESS:-127.0.0.1}:8501`; PostgreSQL e Ollama ficam em redes internas (`compose.dev.yaml` os publica em 127.0.0.1 para diagnóstico). Os Parquets não entram no backup do PostgreSQL: com os ZIPs oficiais de `data/raw/` e o mesmo `SUS_CELL_KEY_SECRET`, reimportar reproduz exatamente os números publicados; sem os ZIPs, guarde também `data/parquet/`. O volume `postgres_data_v2` preserva os documentos entre reinícios, mas o projeto não agenda backup: execute `scripts/backup_postgres.sh <destino fora do volume>` (ou agende-o) e valide a restauração com `pg_restore --clean --if-exists` (o CI faz isso a cada execução). Um teste de `pg_dump` transmitido diretamente para `psql` em banco descartável restaurou os três documentos, seus metadados e os 15 chunks, sem criar arquivos locais. Para acesso remoto, configure proxy TLS, autenticação e backups dos volumes e de `data/parquet/`. `data/raw/`, `data/parquet/` e `data/staging/` não entram na imagem Docker nem no Git.

## Solução de problemas

- **Competência sem dados:** confirme execução `SUCCESS`, contagens reconciliadas, arquivo Parquet e UF selecionada.
- **CSV rejeitado:** confirme separador `;`, codificação Latin-1, colunas obrigatórias, mês da vacinação e UF do estabelecimento.
- **Catálogo sem competência:** atualize e revise o JSON; não invente `resource_id`.
- **RAG legal sem fonte verificada:** confira a URL e o texto jurídico na fonte oficial, registre seu hash e data de obtenção no documento e reindexe.
- **Serviço indisponível:** confira `docker compose ps`, logs e `sus_explorer.diagnose`, preservando os volumes.

## Limitações conhecidas

Em 14 de dezembro de 2026, o CSV de novembro foi publicado nas 27 UFs: 12.874.113 registros válidos e uma linha sem UF rejeitada e registrada na reconciliação operacional. O sistema não fornece autenticação pública nem garantia de adequação clínica ou epidemiológica. O RAG não substitui partições locais reconciliadas para contagem de microdados.
