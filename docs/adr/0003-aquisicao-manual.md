# ADR-0003: Remoção da aquisição automática dos dados oficiais

- **Estado:** revista por [ADR-0006](0006-aquisicao-assistida.md) (download assistido restaurado)
- **Data:** 2026-12-10 (escrita depois do fato, em 2026-12-17)
- **PR:** #103

## Contexto

Depois da ADR-0002 conviviam a ingestão nova e o pipeline anterior de aquisição (fila, worker, download com retomada, população histórica), a integração R2 e a API DEMAS.

## Decisão

Remover a integração R2, o pipeline de aquisição, a API DEMAS, 24 documentos técnicos e os testes correspondentes; a ingestão passa a ler um CSV local já baixado pelo operador.

## Evidência

O PR descreve o que foi removido ("arquitetura legada", "testes obsoletos"). Motivação para remover também o download assistido: não registrada. Não houve medição.

## Consequências

- Código menor e uma só forma de ingestão.
- **Perdido, sem substituto:** download com retomada e conferência, população histórica, fallback para a API DEMAS, a documentação técnica (reduzida ao README) e a validação contra números oficiais publicados.
- O operador baixa à mão até ~7 GiB por mês, extrai o CSV e informa as UFs; isso se repete a cada competência.
