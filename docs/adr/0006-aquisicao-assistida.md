# ADR-0006: Aquisição assistida de uma competência, em serviço isolado

- **Estado:** aceita
- **Data:** 2026-12-17
- **Revê:** [ADR-0003](0003-aquisicao-manual.md)

## Contexto

Desde a ADR-0003 o operador baixava à mão até ~7 GiB de ZIP por mês, extraía o CSV, digitava as UFs e passava o ZIP para conferência. Para o público sem experiência em infraestrutura, isso impedia manter a base atualizada.

## Decisão

`scripts/acquire_month.sh ANO MES` encadeia dois serviços com privilégios separados:

1. `acquire` (`sus_explorer/data/acquire.py`): rede `egress` apenas, sem banco nem credenciais. Baixa a URL do catálogo (só o bucket oficial, sem seguir redirecionamentos), retoma downloads interrompidos com `Range`, exige o tamanho exato e o ETag do catálogo e extrai o único CSV sem passar do tamanho declarado no ZIP. Confere o espaço livre antes de baixar e antes de extrair.
2. `ingest-csv`: rede do banco apenas, dados brutos somente leitura, `--ufs todas`. Confere que o CSV é o conteúdo do ZIP (origem "metadados oficiais") e publica.

O CSV extraído é apagado ao final; o ZIP permanece.

## Evidência

Testes contra um servidor local que imita a origem: download completo, retomada após corte, origem sem suporte a `Range`, ETag errado, bytes a mais, redirecionamento, origem fora da lista, falta de espaço, ZIP com dois arquivos e queda de conexão. Não houve download real nesta mudança.

## Alternativas consideradas

- Restaurar a fila e o worker removidos no #103: mais código e um processo permanente com acesso à internet e ao banco.
- Um único serviço que baixa e importa: juntaria internet e banco no mesmo contêiner.

## Consequências

- Uma competência nacional é obtida e publicada com um comando.
- O ZIP de cada mês continua ocupando disco (até ~7 GiB); apagá-lo é decisão do operador.
- Um mês novo depende do catálogo atualizado e de nova imagem.
- População histórica em lote e detecção de revisões dos arquivos oficiais continuam fora do escopo.
