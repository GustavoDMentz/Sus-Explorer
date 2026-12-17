# ADR-0005: Consulta por filtros sem modelo de linguagem

- **Estado:** aceita
- **Data:** 2026-12-17

## Contexto

Toda pergunta passava pelo planejador com LLM. Avaliação com 30 perguntas e o modelo real: sem o Ollama, 1 de 19 perguntas legítimas era respondida; com ele, ~22 s de mediana por pergunta numa GPU T4. No computador de referência (8 GB, sem GPU), o modelo não cabe junto com o resto. Os erros de período medidos nasciam na interpretação do texto.

## Decisão

A página Explorar oferece uma consulta por filtros que gera o `QueryPlan` direto dos campos escolhidos. O serviço aceita esse plano (`ask(structured_plan=...)`) e pula só a classificação e o planejamento; execução, supressão, perturbação, histórico e texto da resposta são os mesmos. O chat com o modelo continua disponível para frases livres.

## Evidência

Teste no app em execução, com o Ollama desligado e dados sintéticos: agrupamento por vacina em uma UF e intervalo de três meses respondido com o recorte declarado. Testes unitários do formulário e do serviço sem chamada ao modelo.

## Consequências

- O sistema é útil sem GPU e sem modelo.
- Duas formas de perguntar; a consulta por filtros só oferece o que o plano representa exatamente (sem latência e sem município por enquanto).
