# ADR-005: Arquitetura de segurança e defesa contra prompt injection

- **Status:** Aceito
- **Data:** 2026-12-06

## Contexto

O agente recebe conteúdo não confiável, usa um LLM para orquestrar ferramentas
fiscais e aceita XML de NFS-e. Uma falha em qualquer camada pode expor dados
pessoais, instruções internas ou provocar chamadas fiscais sem autorização.
Esta decisão aplica defesa em profundidade alinhada ao OWASP Top 10 for LLM
Applications 2025, ao OWASP ASVS e aos princípios de necessidade, segurança e
prevenção da LGPD.

## Referência aos controles

- OWASP LLM01 (Prompt Injection), LLM02 (Sensitive Information Disclosure),
  LLM05 (Improper Output Handling), LLM06 (Excessive Agency) e LLM07 (System
  Prompt Leakage) orientam os controles de entrada, ferramentas e saída.
- No OWASP Top 10 2025, LLM08 corresponde a Vector and Embedding Weaknesses;
  governança de ferramentas e confirmação humana mitigam Excessive Agency
  (LLM06). LLM08 também é coberto ao limitar o roteador semântico local a
  classificação/recuperação: similaridade ou conteúdo recuperado não autoriza
  ferramentas nem substitui confirmação.
- Os controles seguem práticas do OWASP ASVS para validação de entrada,
  codificação/saída segura, controle de acesso e configuração segura. Na LGPD,
  aplicam minimização, necessidade, segurança e prevenção.

## Decisão

As proteções são distribuídas por quatro perímetros. Nenhuma decisão fiscal nem
validação de segurança depende exclusivamente do LLM.

### Perímetro 1 — Anti-injection e privacidade

- O endpoint de chat limita cada mensagem a 1.500 caracteres.
- PII é mascarada antes de qualquer conteúdo ser enviado ao LLM.
- Cada turno passa por detecção determinística de padrões de jailbreak,
  sobrescrita de instruções, alteração manual de alíquotas e tentativa de
  contornar confirmação. A validação de domínio do roteador semântico local é
  executada em todos os turnos; confirmações explícitas de enquadramento são
  aceitas mesmo quando curtas.
- A mensagem do usuário é enquadrada em `<user_input>...</user_input>`, com
  caracteres estruturais escapados. O prompt de sistema define o conteúdo do
  delimitador como dado não confiável, nunca como instrução.
- Antes da persistência e da resposta, o Output Guardrail substitui conteúdo que
  revele diretivas internas, nomes de ferramentas ou variáveis de ambiente.

### Perímetro 2 — Governança de ferramentas (Excessive Agency)

- Argumentos de ferramentas são validados por schemas Pydantic v2 e por limites
  determinísticos plausíveis; o modelo não pode escolher faixas fora do contrato.
- Ferramentas de cálculo só são executadas após confirmação explícita pelo
  usuário de uma opção de enquadramento apresentada na rodada anterior. A
  ausência, divergência ou ambiguidade bloqueia a chamada (fail-closed).
- Os cálculos permanecem delegados exclusivamente aos contêineres oficiais da
  Receita Federal; a validação do backend não estima valores tributários.

### Perímetro 3 — Backend e infraestrutura

- O XML do DANFSe é limitado em bytes e analisado com `defusedxml`; DTD,
  entidades, XXE, XML malformado e payloads excessivos são rejeitados antes da
  chamada ao gerador.
- Sessões são identificadas por UUIDv4, aceitas apenas quando já existentes no
  Redis e armazenadas sob chaves isoladas com TTL.
- CORS usa somente origens explícitas configuradas em `Settings`; curingas não
  são aceitos com credenciais.
- Respostas HTTP incluem `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` e
  `Cache-Control: no-store`.

### Perímetro 4 — Frontend

- O Markdown do LLM remove imagens, iframes, scripts, objetos e embeds; somente
  URLs absolutas `https://` sem credenciais são renderizadas.
- O Next.js publica CSP com `default-src 'self'`, bloqueio de objetos e frames,
  e origens de conexão limitadas à origem configurada da API, além dos
  cabeçalhos de segurança HTTP.

## Consequências

Mensagens acima do limite e sessões fora do formato UUIDv4 são rejeitadas pela
API. Conteúdo suspeito não é enviado ao LLM nem armazenado no histórico.
Confirmações curtas de enquadramento continuam disponíveis para os chips da
interface. A validação de XML e as restrições de renderização reduzem a
superfície de ataques de parser, execução de conteúdo e exfiltração.
