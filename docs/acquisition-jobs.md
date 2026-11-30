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
worker exige pelo menos duas vezes o maior ZIP da execução mais a margem
`ACQUISITION_MIN_FREE_GIB`, para acomodar um arquivo parcial e o ZIP final. A
estimativa deduplica UFs de uma mesma competência: o ZIP nacional é baixado
uma vez e processado por UF sequencialmente.

Se `ACQUISITION_DELETE_STAGING_AFTER_SUCCESS=0`, a reserva aumenta para os
ZIPs finais de todas as competências selecionadas mais um parcial; a estimativa
e o worker aplicam essa mesma regra.

Pausar ou cancelar é aplicado em fronteiras seguras: durante download, entre
blocos; durante importação, entre UFs. Não interrompe uma transação de UF em
curso. Nenhum job é criado no boot e nenhum download começa sem autorização
explícita na interface.
