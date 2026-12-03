# Aquisição oficial sob demanda

O `acquisition-worker` é o único serviço que baixa ou importa arquivos. O
Streamlit usa o perfil PostgreSQL de leitura: cria jobs, exibe estimativas e
solicita pausa, retomada ou cancelamento, mas não possui a senha de ingestão.

Um job persiste as competências mensais/UF, metadados do catálogo, tamanho
esperado, bytes recebidos, contagens reconciliadas, checkpoints e estado. O
worker adquire o job com lease no PostgreSQL; um job cuja lease expirou pode ser
retomado por um worker posterior. O lease padrão é 900 segundos, maior que o
timeout padrão de uma operação longa de ingestão; o worker também o renova após
cada lote persistido. O download conserva `.part` apenas quando a URL, ETag e
tamanho continuam compatíveis.

`ACQUISITION_MAX_CONCURRENT_JOBS` é fixado em `1`: a fila é persistente e
recuperável, mas processar ZIPs nacionais em paralelo multiplicaria o I/O de
disco. Um advisory lock PostgreSQL global aplica esse limite mesmo se o serviço
for escalado indevidamente. A aplicação monta o staging somente para leitura e
apenas o worker pode escrever nele.

O worker processa uma competência nacional por vez. O ZIP pode ser nacional,
mas a importação filtra `sg_uf_estabelecimento` em streaming e a transação por
UF continua atômica. O arquivo criado pelo job pode ser removido somente depois
de reconciliação bem-sucedida, controlada por
`ACQUISITION_DELETE_STAGING_AFTER_SUCCESS=1`; registros já importados nunca são
apagados.

Defina `ACQUISITION_STAGING_DIR` para uma unidade com espaço suficiente. Antes
de enfileirar, a interface consulta o catálogo e faz `HEAD` nos recursos. O
worker exige o maior ZIP da execução mais a margem
`ACQUISITION_MIN_FREE_GIB` quando a remoção após sucesso está habilitada. O
CSV não é extraído: ele é lido diretamente do ZIP em streaming. Durante o
download existe somente o arquivo `.part`, que é renomeado atomicamente para
o ZIP final; portanto não se reserva uma cópia completa adicional. A estimativa
deduplica UFs de uma mesma competência: o ZIP nacional é baixado uma vez e
processado por UF sequencialmente.

Se `ACQUISITION_DELETE_STAGING_AFTER_SUCCESS=0`, a reserva é a soma dos ZIPs
finais das competências selecionadas. Um ZIP preservado com ETag, tamanho e
SHA-256 compatíveis é reutilizado por um job posterior para outra UF; isso troca
mais disco persistente por menos rede e evita download duplicado.

Pausar ou cancelar é aplicado em fronteiras seguras: durante download, entre
blocos; durante importação, entre UFs. Não interrompe uma transação de UF em
curso. Antes da homologação, nenhum job é criado no boot e nenhum download
começa sem autorização explícita; a autorização nacional posterior está descrita
na seção seguinte.

## População histórica nacional

Maio de 2026 é exclusivamente a competência de homologação. Com
`HISTORICAL_POPULATION_ENABLED=1`, depois que as 27 UFs
de maio de 2026 tiverem `SUCCESS` reconciliado, o `acquisition-worker` consulta
a busca oficial do portal e descobre os anos publicados; não há uma lista ou
intervalo histórico fixo no código. Em cada vez que a fila fica vazia, ele
enfileira somente a próxima competência mensal que ainda tenha UFs pendentes.
Assim, o worker continua após reinícios, mantém um ZIP por vez e não depende da
sessão Streamlit nem do Ollama. A consulta ao catálogo é limitada por
`HISTORICAL_POPULATION_DISCOVERY_SECONDS` (900 por padrão), não pelo ciclo de
polling do worker.

O valor padrão é `0` enquanto a homologação da publicação Parquet e do executor
DuckDB não estiver concluída. A fila existente continua persistida.

Uma falha de catálogo não é tratada como fim de histórico e não cria um job.
O catálogo continua sendo a autoridade: recursos listados mas indisponíveis e
anos cuja página não possa ser lida ficam fora de "reconciliados". A cobertura
deve ser reportada por `sus_explorer.historical_population.summary`, que
separa recursos descobertos/elegíveis, partições reconciliadas e pendentes.

## População manual limitada

Em **Disponibilidade dos dados → Gerenciar aquisições oficiais → Preparar
população inicial**, escolha o intervalo, as UFs e o máximo de competências.
Primeiro use **Estimar população inicial**: ela consulta somente catálogo e
`HEAD`, calcula os ZIPs nacionais únicos e o staging mínimo por competência.
Depois da confirmação explícita, a aplicação cria um job por competência. O
worker processa essa fila sequencialmente, lê o CSV diretamente do ZIP,
persiste todas as UFs selecionadas e remove o ZIP temporário somente depois da
reconciliação bem-sucedida. Uma falha ou interrupção deixa checkpoint e não
promove a competência como reconciliada.
