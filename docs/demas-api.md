# API oficial DEMAS para doses aplicadas do PNI

Fonte de contrato: `https://apidadosabertos.saude.gov.br/static/swagger.json`.
Interface Swagger: `https://apidadosabertos.saude.gov.br/v1/`.

Em 30/11/2026, o contrato Swagger 2.0 versão 1.8.32 declarou os endpoints
`GET /vacinacao/doses-aplicadas-pni-2020` até
`GET /vacinacao/doses-aplicadas-pni-2026`, no domínio
`https://apidadosabertos.saude.gov.br`. A interface `/v1/` não é prefixo de
execução desses endpoints.

As respostas JSON observadas têm a chave `doses_aplicadas_pni`, com uma lista
de registros. O contrato declara paginação por `limit` (máximo 1000), `offset`
ou `pagina`, mas não declara totalizador nem agregações.

| Ano | Filtro de estabelecimento declarado | Observação |
| --- | --- | --- |
| 2020 | `uf_estabelecimento` | Pode ser usado somente com paginação completa. |
| 2021 | `uf_estabelecimento` | Pode ser usado somente com paginação completa. |
| 2022 | nenhum equivalente | `uf_paciente` não equivale à UF de estabelecimento. |
| 2023 | `uf_estabelecimento` | Pode ser usado somente com paginação completa. |
| 2024--2026 | nenhum | Não permite responder por UF ou município sem varrer o ano nacional. |

O SUS Explorer aceita a fonte direta somente quando todos os filtros do plano
podem ser preservados e a última página confirma completude antes do limite
operacional. Um limite atingido, filtro ausente, formato inválido, HTTP 429 ou
falha de conexão não é convertido em zero doses.

SIES não substitui estes endpoints: seus dados descrevem solicitação e
distribuição de imunobiológicos, não doses aplicadas. Indicadores de cobertura
também não equivalem a eventos de vacinação sem compatibilidade metodológica
demonstrada.
