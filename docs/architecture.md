# Arquitetura do SUS Explorer

O fluxo ativo é Streamlit (`app.py`) → `SUSExplorer.ask()` → planejador determinístico ou Ollama → `QueryPlan` validado → `DataProviderRouter` → PostgreSQL reconciliado ou API oficial DEMAS → agregado determinístico → recuperação documental opcional em pgvector → Ollama → resultado com proveniência analítica e fontes documentais separadas.

Consultas simples, completas e sem qualificadores implícitos usam o **fast path**: o planejador determinístico resolve códigos e nomes oficiais de UF, PostgreSQL executa o agregado parametrizado e uma resposta determinística descreve o resultado. A gramática do fast path precisa consumir a pergunta inteira; qualquer trecho que não possa ser representado encaminha o texto original ao planejador semântico. Este também passa por uma verificação independente de cobertura de período e sexo explícitos antes da execução. Assim, uma contagem não espera por uma segunda geração textual e nenhum dos dois caminhos pode executar uma versão mais ampla de uma consulta que esses controles reconheçam. Consultas multidimensionais ou interpretativas continuam no **deep path** tipado, com Ollama e RAG somente quando necessários. Cada execução recebe `trace_id` e informa tempos de planejamento, SQL, recuperação e geração; se a redação falhar depois do SQL, o agregado e sua proveniência continuam disponíveis por fallback determinístico.

## Dados analíticos

`datasus_ingestion_runs` registra origem, hash, competência, contagens e estado. `datasus_raw_records` preserva o conteúdo original e seu histórico; `immunization_records` mantém a projeção estruturada de identidade, vacina, dose, data e local. O executor seleciona somente a última ingestão `SUCCESS` de cada competência cuja contagem corresponde à origem declarada. Ausência ou ingestão parcial não vira zero. Contagens, agrupamentos, séries e latência são SQL parametrizado; diferenças temporais e percentuais continuam no módulo Python existente. O modelo de linguagem não produz SQL nem calcula doses.

O roteador reutiliza primeiro uma partição PostgreSQL reconciliada; se ela não existir e `SUS_EXPLORER_DATA_PROVIDER=auto`, pode tentar a API oficial DEMAS. A API é permitida somente para planos que ela represente integralmente e cuja paginação termine antes do limite configurado. A operação normal não importa `pyarrow`, não abre Parquet e não usa credenciais R2. Os módulos `pni.py`, `hybrid.py`, `data/remote/r2.py` e `data/persistence/ingest_r2.py` permanecem como ferramentas legadas isoladas para migração e comparação.

Quando não há fonte remota metodologicamente compatível, a interface mostra as
competências ausentes e exige estimativa oficial e autorização explícita. Ela
cria um job no PostgreSQL; o `acquisition-worker`, com a credencial `INGEST`,
é o único processo que baixa e importa. O job mantém lease, estado, checkpoint,
bytes e contagens; uma retomada usa o `.part` e o checkpoint validados, sem
tratar uma partição parcial como resultado completo. Consulte
[aquisição sob demanda](acquisition-jobs.md).

## Conhecimento documental

A migration 007 cria `knowledge_documents`, `knowledge_chunks` (`vector(1024)`) e `knowledge_indexing_attempts`. Arquivos públicos escolhidos pelo operador são divididos em trechos, transformados em embeddings pelo Ollama e gravados em uma transação por documento. A busca por cosseno filtra fonte e identidade do modelo por nome mais digest. Perguntas analíticas simples dispensam busca vetorial; perguntas interpretativas, temporais ou que mencionam documentação recuperam evidências. O Ollama sintetiza uma resposta em português a partir dessas evidências e, quando disponível, do agregado já calculado; não calcula os indicadores. O backend acrescenta referências `arquivo#chunk-N` vindas das linhas persistidas e a interface mostra os trechos consultados. Instruções dentro de documentos são tratadas como conteúdo não confiável. Sem evidências verificáveis, a resposta documental declara contexto insuficiente.

## Fontes e migração

A fonte histórica ativa antes desta mudança era o espelho `healthbr-data/sipni/microdados/` no Cloudflare R2. O sistema também preserva os ZIPs mensais oficiais do OpenDataSUS para importação explícita: `incremental_import.py` mantém uma competência no staging, retoma o download e importa UFs sequencialmente; `ingest_csv.py` filtra a UF e grava em lotes. A fonte remota direta é a API DEMAS, com endpoints anuais rigidamente registrados no cliente. O leitor R2 permanece isolado para auditoria/migração legada. Consulte [fontes](data-sources.md), [migração](data-migration.md), [banco](database.md) e [RAG](rag.md).

## Limites

O repositório não possui API REST separada: o frontend é Streamlit. O índice documental tem somente o escopo de documentação pública do projeto, sem upload ou permissões por organização. O volume integral de microdados exige dimensionamento de disco, RAM, índices e tempo de importação; a validação de uma partição não comprova migração completa nem equivalência de todas as consultas.
