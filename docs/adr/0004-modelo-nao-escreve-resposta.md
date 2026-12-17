# ADR-0004: O modelo não escreve texto exibido ao usuário

- **Estado:** aceita
- **Data:** 2026-12-16
- **PR:** #106 (merge com #107)

## Contexto

O #107 reativava a síntese livre nas respostas documentais: o modelo redigia o texto, e bastava citar um identificador de trecho existente. Num modelo de 4B, uma afirmação falsa passaria com uma fonte verdadeira embaixo.

## Decisão

Números são calculados e escritos por código. Respostas documentais são citações literais de frases inteiras da fonte, conferidas contra o texto armazenado; o modelo só escolhe os trechos. Se a escolha não passa na conferência, aparece o trecho escolhido deterministicamente ou "contexto insuficiente".

Decisão do responsável pelo projeto, no merge: preferir os dados literais a uma resposta mais fluente.

## Evidência

Avaliação com o modelo real (Kaggle, GPU T4): nenhuma resposta documental fora das citações literais.

## Alternativas consideradas

- Síntese livre com verificação de citação (#107): rejeitada pelo risco acima.
- Síntese marcada como "não verificada", com as citações ao lado: rejeitada; afirmações falsas sem números continuariam passando.

## Consequências

- Respostas menos fluentes ("A documentação registra: …").
- As melhorias do #107 que não dependem da síntese (IDs curtos, diagnósticos, referências cruzadas da Constituição) foram mantidas.
