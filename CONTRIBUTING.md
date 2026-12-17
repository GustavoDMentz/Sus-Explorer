# Como contribuir

Combinados da equipe. A proteção da `master` garante só a parte automática (os 3 checks do CI para todos); o resto depende de nós.

## Antes de começar

- **Mudança de comportamento** (nova pergunta suportada, novo dado, mudança de resposta): abra uma issue com o modelo "Mudança" e escreva o **critério de aceitação**, de preferência como exemplos de pergunta e resultado esperado.
- **Mudança estrutural** (armazenamento, motor de consulta, modelo, fonte de dados, remoção de funcionalidade ou de testes): escreva um ADR em `docs/adr/` com a evidência medida, antes do merge.
- Leia [docs/arquitetura.md](docs/arquitetura.md) para saber onde mexer.

## Durante

- **Defeito:** primeiro um teste que falha no código atual, depois a correção.
- Estados, meses e normalização de texto vêm de `sus_explorer/lexicon.py`.
- Uma variável de ambiente nova entra no `.env.example`.
- Uma mudança que exija ação de quem já usa o sistema entra no `CHANGELOG.md`, em **Ação necessária**.
- Commits pequenos, com mensagem em português que diga o quê e por quê.

## Revisão

Áreas em que a outra pessoa revisa antes do merge, por combinado (a `master` não exige aprovação):

| Área | Arquivos |
|---|---|
| Privacidade | `disclosure.py`, `parquet_store.cell_key`, supressão e ruído no `duckdb_executor.py` |
| Interpretação das perguntas | `planner_coverage.py`, `semantic_normalizer.py`, `llm.py`, `schemas.py` |
| Cálculo | `duckdb_executor.py`, `answer_format.py` |
| Dados e integridade | `ingest_parquet.py`, `parquet_store.py`, `acquire.py`, migrações |
| Segurança | `auth.py`, `model_gateway.py`, `compose.yaml`, workflows |

Fora dessas áreas, publicar sem revisão é aceitável, desde que o CI esteja verde. Quem revisa confere o critério de aceitação da issue e o "Como foi verificado" do PR.

## Publicar

1. Branch, push e os 3 checks verdes.
2. PR (ou, para mudanças pequenas fora das áreas acima, `git push origin <branch>:master`).
3. Depois de uma versão nova no `CHANGELOG.md`, a tag: `git tag vX.Y.Z && git push origin vX.Y.Z`.
