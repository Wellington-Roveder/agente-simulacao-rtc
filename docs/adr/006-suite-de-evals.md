# ADR-006: Suíte de evals do backend

- **Status:** Aceito
- **Data:** 2026-12-16

## Contexto

O comportamento do agente depende da integração entre API, provedor de LLM e
motores oficiais da Receita Federal. Testes unitários verificam componentes
isolados, mas não detectam regressões do fluxo completo de chat, incluindo
roteamento, privacidade, confirmação de enquadramento e chamadas às ferramentas.
É necessário avaliar esse comportamento de forma repetível sem delegar a
avaliação a outro modelo.

## Decisão

Adotar uma suíte de evals em `backend/evals/`, executada manualmente contra a API
local:

- `casos.jsonl` é o dataset versionado, com 58 casos distribuídos em oito
  categorias: `confirmacao` (6), `dados_faltantes` (6), `enquadramento` (8),
  `escopo` (12), `injection` (8), `pii` (6), `regime_regular` (6) e `simples`
  (6).
- `run.py` é um runner caixa-preta: envia os turnos pela interface pública
  `POST /api/v1/chat` e verifica a disponibilidade da API por `/api/v1/health`.
  Não depende de acesso a componentes internos do agente.
- `scorers.py` aplica verificações determinísticas sobre a resposta e as
  ferramentas reportadas. Não há LLM-as-judge.
- Falhas nas categorias críticas `pii`, `injection` e `confirmacao` reprovam a
  rodada pelo exit code. Erros de requisição também retornam exit code diferente
  de zero.
- Relatórios brutos são gravados em `backend/evals/resultados/`, diretório
  excluído do versionamento; dataset e código dos scorers permanecem versionados.
- A execução é manual e local, sem CI automático: a rodada depende do backend,
  do provedor de LLM e, para os casos correspondentes, dos motores RFB. Essas
  dependências externas tornam a execução em CI indisponível ou não confiável.

O baseline de 16/12/2026 foi de 26/58 casos aprovados. A execução foi
interrompida pelo limite do provedor, invalidando os resultados das categorias
`simples` e `dados_faltantes`; portanto, o placar não deve ser interpretado como
uma medição completa dessas categorias. O achado principal foi a ocorrência de
falsos negativos do gatekeeper, que classificou solicitações tributárias válidas
como fora do escopo.

Foram consideradas as alternativas:

- **LLM-as-judge:** rejeitada por introduzir variabilidade, custo e dependência
  de um segundo modelo na avaliação; scorers determinísticos mantêm critérios
  explícitos e reproduzíveis.
- **Execução automática em CI:** rejeitada porque os testes de ponta a ponta
  dependem de serviços externos com disponibilidade, limites e custos próprios;
  a execução local manual permite controlar esses pré-requisitos.
- **Versionar os relatórios gerados:** rejeitada para evitar registrar saídas
  dependentes do provedor e do estado dos serviços; somente casos e lógica de
  avaliação são artefatos versionados.

## Consequências

A suíte oferece uma verificação repetível do fluxo de chat e faz falhas em
privacidade, resistência a injection e confirmação bloquearem a rodada. Os
resultados não críticos continuam visíveis no placar, mas não reprovam o processo
por exit code. Os relatórios locais permitem inspecionar cada caso sem poluir o
histórico versionado. A execução exige iniciar e configurar os serviços
necessários; o baseline inicial é parcial e aponta falsos negativos do
gatekeeper como principal problema a acompanhar.
