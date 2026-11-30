# Fontes de dados

## Catálogo de capacidades

| Tipo de fonte | Uso no SUS Explorer | Capacidades verificadas | Limite que impede substituição |
| --- | --- | --- | --- |
| Microdados ZIP mensais OpenDataSUS | Fonte analítica persistida | UF, município de estabelecimento, período, imunizante, sexo e faixa etária após importação/reconciliação | Exige aquisição explícita e espaço de staging; não é baixado automaticamente |
| API pública DEMAS | Consulta direta efêmera | Contagem apenas quando todos os filtros cabem no contrato e todas as páginas terminam no limite | Sem agregação/totalizador; contratos recentes não têm filtros de UF/município/imunizante/faixa etária |
| Catálogo OpenDataSUS | Descoberta e estimativa | Recursos, URL, ETag, `Last-Modified` e tamanho via `HEAD` | Não contém eventos nem responde contagens epidemiológicas |
| Indicadores/TABNET | Contexto metodológico futuro | Indicadores agregados compatíveis somente quando a definição for comprovada | Cobertura vacinal não é contagem de doses aplicadas |
| SIES | Não elegível para esta métrica | Solicitação e distribuição de imunobiológicos | Doses distribuídas não são doses aplicadas |

## Fonte analítica

O produto consulta eventos públicos de vacinação do SI-PNI por duas rotas oficiais: partições previamente reconciliadas dos ZIPs mensais do OpenDataSUS e a API de Dados Abertos do DEMAS. A rota direta usa somente `GET https://apidadosabertos.saude.gov.br/vacinacao/doses-aplicadas-pni-{ano}` e é selecionada apenas quando a API pode representar o plano inteiro e sua paginação termina no limite configurado.

O Swagger oficial está em `https://apidadosabertos.saude.gov.br/static/swagger.json`; a página `https://apidadosabertos.saude.gov.br/v1/` é somente a interface Swagger. Em 30/11/2026, o contrato declarou paginação por `limit` (máximo 1000), `offset` ou `pagina`, mas não declarou agregações nem totalizador. Somente os contratos de 2020, 2021 e 2023 declararam `uf_estabelecimento`; 2022 declara `uf_paciente`, que não é equivalente, e 2024--2026 não declaram filtro de UF. Por isso a aplicação não aceita ampliar localmente uma consulta para o ano nacional nem apresenta uma página parcial como total.

O cliente mantém uma página em memória apenas durante a contagem, não persiste microdados, não os registra em logs e nunca os envia ao modelo.

## Aquisição quando a API não basta

Uma consulta que exija município, imunizante, sexo ou faixa etária não é ampliada para um resultado anual da API. Quando não houver partição PostgreSQL reconciliada nem consulta DEMAS integralmente recuperável, a interface informa as competências mensais/UF necessárias e oferece uma verificação somente leitura do catálogo e dos tamanhos oficiais (`HEAD`). Ela não baixa nada.

O operador estima e autoriza a aquisição na interface; ela cria um job persistente
para o worker com o perfil `INGEST`, preservando `.part`, checkpoint por UF,
hash e reconciliação. Não há download automático nem PowerShell obrigatório no
fluxo normal. Para `ano=2026/mes=05/uf=RS`, o fluxo é uma única competência
nacional filtrada localmente para RS; a pergunta por Porto Alegre passa a ser
respondida pelo PostgreSQL apenas depois que essa partição atingir `SUCCESS`
reconciliado. Os comandos em `acquisition_details` permanecem apenas como
alternativa técnica assistida.

SIES é outra fonte oficial presente no catálogo, mas descreve doses solicitadas/distribuídas, não doses aplicadas. Não é um fallback epidemiologicamente compatível para estas consultas. TABNET e indicadores de cobertura podem ser úteis para seus próprios indicadores, mas não substituem uma contagem de eventos de doses aplicadas sem demonstrar a mesma definição, período e geografia.

O catálogo oficial é descoberto sem gravar no banco:

```bash
python -m sus_explorer.data.remote.opendatasus_catalog \
  --years 2020 2021 2022 2023 2024 2025 2026 \
  --manifest audit/opendatasus-pni.json
```

Use `--write` somente após revisar as diferenças. `ETag`, tamanho e `Last-Modified` detectam possíveis republicações; SHA-256 do arquivo baixado identifica o snapshot efetivamente importado.

## Escopo semântico

Uma linha representa um evento de dose registrada, não uma pessoa única, atendimento, procedimento ambulatorial, valor financeiro ou cobertura vacinal. A geografia é do estabelecimento de vacinação. Ausência de uma competência completa significa indisponibilidade, nunca zero automático.

Os leitores R2/Parquet permanecem isolados para migração legada e auditoria. Eles não são fallback do serviço normal.

Na observação somente leitura registrada em `audit/opendatasus-pni-2026-11-25.json`, 83 competências mensais estavam listadas e os 83 ZIPs responderam HTTP 200, somando 218.287.675.742 bytes comprimidos. O maior arquivo observado tinha 7.533.194.223 bytes. Isso não comprova linhas por UF, integridade integral ou carga no PostgreSQL.
