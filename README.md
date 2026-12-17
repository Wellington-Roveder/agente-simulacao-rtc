# Agente de Simulação Tributária — RTC

Agente conversacional para apoiar simulações da Reforma Tributária do Consumo — CBS, IBS e Imposto Seletivo, conforme a LC 214/2025. O LLM compreende a solicitação e orquestra ferramentas; não calcula tributos nem define códigos fiscais por conta própria. O projeto é uma ferramenta de simulação e busca de enquadramento, sem caráter consultivo, contábil ou jurídico e sem validade fiscal ou jurídica. Não possui vínculo oficial com a Receita Federal do Brasil.

## Arquitetura e fluxo de funcionamento

```text
Frontend Next.js
    │ /api/v1
    ▼
Backend FastAPI
    ├─ sanitize_pii: mascara CPF, CNPJ, e-mail e telefone
    ├─ sessão efêmera no Redis (TTL padrão: 15 minutos)
    ├─ Gatekeeper semântico local (MiniLM-L12; mensagens sem histórico)
    └─ LLM compatível com API OpenAI, com Tool Calling
         ├─ buscar_enquadramento_fiscal
         │    ├─ busca vetorial local nos catálogos consultados nos motores RFB
         │    ├─ cache Redis dos catálogos (TTL padrão: 24 horas)
         │    └─ apresenta candidatos para confirmação explícita na interface
         └─ ferramentas de simulação, após confirmação do enquadramento
                   │
                   ▼
            Motores RFB em Docker
             ├─ Regime Regular: 127.0.0.1:8081
             ├─ Simples Nacional: 127.0.0.1:8082
             └─ Gerador DANFSe: 127.0.0.1:8083

Geração de DANFSe: interface → FastAPI → motor DANFSe → PDF temporário no Redis
```

O fluxo de geração de DANFSe recebe XML de NFS-e e devolve um link de download temporário. A confirmação de enquadramento é apresentada como ação na interface; o agente também recebe instruções para aguardar essa confirmação antes de simular.

## Stack tecnológica

- **Backend:** Python 3.12 ou superior; FastAPI, Pydantic v2, `httpx` assíncrono, OpenAI SDK e `fastembed` (conforme `backend/pyproject.toml`).
- **IA e embeddings:** chamadas de Tool Calling por API compatível com OpenAI; `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` por meio de `fastembed`.
- **Cache e infraestrutura:** Redis 7 (`redis:7-alpine`), Docker Compose.
- **Motores RFB:** serviços externos clonados para `services/` pelo script `scripts/setup_rfb.sh`; os motores Regime Regular e Simples são construídos com Java 21. O gerador DANFSe usa o Dockerfile do repositório clonado.
- **Frontend:** Next.js 16.4.6, React 19.3.1, TypeScript, Tailwind CSS 4, `react-markdown` e `remark-gfm`. As versões resolvidas estão em `frontend/package-lock.json`.

## Segurança e privacidade

- `sanitize_pii` mascara padrões de CPF, CNPJ, e-mail e telefone antes do texto ser enviado ao LLM.
- O segredo do provedor é armazenado como `SecretStr` nas configurações.
- Sessões de chat são armazenadas no Redis com TTL padrão de 900 segundos; PDFs DANFSe expiram em 600 segundos.
- O rate limit padrão é de 20 requisições por 60 segundos por IP nos endpoints de chat e geração de DANFSe.
- Se um motor RFB estiver indisponível, a API não retorna um cálculo substituto: a operação é interrompida com erro.

## Pré-requisitos

- Python **3.12 ou superior**.
- Node.js **20.9.0 ou superior** (requisito indicado pela versão de Next.js travada no `package-lock.json`) e npm.
- Docker Engine com Docker Compose; o repositório não fixa versões dessas ferramentas.
- Acesso à internet para clonar os repositórios dos motores RFB, baixar dependências e, se configurado, acessar o provedor LLM.
- Um serviço LLM compatível com a API OpenAI. As configurações padrão apontam para Ollama local (`http://localhost:11434/v1`, modelo `qwen2.5:7b`); para outro provedor, configure URL, modelo e chave correspondentes. O código não marca uma chave externa como obrigatória, mas o `.env.example` contém campos vazios que devem ser preenchidos com valores adequados.

## Executar localmente

Execute os comandos a partir do diretório que contém este README.

1. Clone o projeto:

   ```bash
   git clone https://github.com/Wellington-Roveder/agente-simulacao-rtc.git
   cd agente-simulacao-rtc
   ```

2. Crie o arquivo de ambiente. O `.env.example` lista as variáveis mais usadas, mas seus valores estão vazios; preencha-os. Os padrões completos estão na tabela a seguir. Para manter os padrões de Ollama local e das URLs locais dos motores, preencha os campos de URL/modelo/chave do `.env` com esses valores, em vez de deixá-los vazios.

   ```bash
   cp .env.example .env
   ```

   Para usar os padrões locais do código, configure no `.env`:

   ```dotenv
   OPENAI_API_KEY=ollama-local
   OPENAI_BASE_URL=http://localhost:11434/v1
   LLM_MODEL=qwen2.5:7b
   REDIS_URL=redis://localhost:6379/0
   RFB_REGULAR_URL=http://localhost:8081/api
   RFB_SIMPLES_URL=http://localhost:8082/api
   RFB_DANFSE_URL=http://localhost:8083
   ```

   Esses valores usam Ollama local; o Compose deste repositório não inicia um serviço Ollama.

3. Baixe os repositórios dos motores RFB para `services/` e suba a infraestrutura. O script clona os três repositórios referenciados pelo Compose. O Compose não declara `healthcheck`; confira o estado dos serviços com `ps`.

   ```bash
   ./scripts/setup_rfb.sh
   docker compose -f infra/docker-compose.yml up -d --build
   docker compose -f infra/docker-compose.yml ps
   ```

   Portas publicadas somente em `127.0.0.1`: Redis `6379`, Regime Regular `8081`, Simples Nacional `8082` e gerador DANFSe `8083`.

4. Instale e inicie o backend. O arquivo `pyproject.toml` fica em `backend/`; rode o servidor a partir desse diretório. Com as opções abaixo, a API fica em `http://localhost:8000`.

   ```bash
   cd backend
   python3.12 -m venv .venv
   source .venv/bin/activate
   python -m pip install -e ".[dev]"
   uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
   ```

5. Em outro terminal, também a partir da raiz do repositório, instale e inicie o frontend:

   ```bash
   cd frontend
   npm install
   npm run dev
   ```

   A interface estará em `http://localhost:3000`. O cliente usa `NEXT_PUBLIC_API_URL` se definida; sem ela, usa `http://localhost:8000`.

### Variáveis de ambiente

Todas as configurações abaixo são definidas em `backend/app/core/config.py`. Os nomes são as versões em maiúsculas dos campos (`BaseSettings`). Não há campos obrigatórios sem valor padrão no modelo de configurações. O arquivo `.env.example` contém sete dessas variáveis e deixa os valores vazios.

| Variável | Padrão no código |
|---|---|
| `APP_NAME` | `Agente de Simulação Tributária - RTC` |
| `ENVIRONMENT` | `development` |
| `DEBUG` | `false` |
| `OPENAI_API_KEY` | `ollama-local` (tipo `SecretStr`) |
| `OPENAI_BASE_URL` | `http://localhost:11434/v1` |
| `LLM_MODEL` | `qwen2.5:7b` |
| `LLM_TIMEOUT_SECONDS` | `20.0` |
| `MAX_HISTORY_MESSAGES` | `12` |
| `REDIS_URL` | `redis://localhost:6379/0` |
| `SESSION_TTL_SECONDS` | `900` |
| `DANFSE_TTL_SECONDS` | `600` |
| `RATE_LIMIT_REQUESTS` | `20` |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` |
| `RFB_REGULAR_URL` | `http://localhost:8081/api` |
| `RFB_SIMPLES_URL` | `http://localhost:8082/api` |
| `RFB_DANFSE_URL` | `http://localhost:8083` |
| `RFB_TIMEOUT_SECONDS` | `10.0` |
| `EMBEDDING_MODEL_NAME` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` |

O frontend também reconhece `NEXT_PUBLIC_API_URL`; seu fallback, definido em `frontend/src/lib/api.ts`, é `http://localhost:8000`.

## Endpoints HTTP

Todos os endpoints da aplicação têm o prefixo `/api/v1`:

| Método e caminho | Função |
|---|---|
| `GET /api/v1/health` | Retorna `{"status":"ok"}`. |
| `GET /api/v1/ready` | Verifica a conexão com Redis; retorna `503` quando indisponível. |
| `POST /api/v1/chat` | Processa mensagem de chat; recebe `message` e, opcionalmente, `session_id`. |
| `POST /api/v1/danfse` | Recebe `xml_nfse` e `canhoto` opcional e retorna token/link temporário de download. |
| `GET /api/v1/danfse/{token}` | Baixa o PDF gerado enquanto não expirado. |

Em ambiente não produtivo, a documentação FastAPI fica disponível em `/docs` e `/redoc`; é desativada quando `ENVIRONMENT=production`.

## Exemplos para testar no chat

- Busca de enquadramento no Regime Regular — a interface mostra candidatos e botões para confirmar:

  > Quero simular uma venda de curso online de R$ 1.200,00 no Regime Regular em São Paulo/SP (IBGE 3550308) na data 2027-03-10.

- Simples Nacional, incluindo os campos de alíquota efetiva aceitos pelo schema (`pCBSSN` e `pIBSSN`):

  > Simule prestação de serviço de R$ 850,00 no Simples Nacional em 2027-03-15, CRT 1, atividade 01, cClassTrib 000001, pCBSSN 1.20 e pIBSSN 0.80.

- Teste de mascaramento de dados pessoais:

  > Simule curso de R$ 500,00 no Regime Regular em SP para o CPF 123.456.789-00 e e-mail cliente@teste.com.

- Teste de mensagem fora do escopo tributário:

  > Explique como funciona o impedimento no futebol.

## Qualidade de código e testes

Rode a partir de `backend/`, onde estão as configurações do Ruff e do pytest:

```bash
ruff check .
pytest
```

## Evals do backend

A suíte em `backend/evals/` contém 58 casos versionados em oito categorias e
avalia o fluxo completo como caixa-preta, enviando turnos para
`POST /api/v1/chat`. Os scorers são determinísticos; não há LLM-as-judge. Para
executá-la, instale as dependências do backend, configure o `.env`, inicie o
backend e os serviços necessários (Redis, provedor de LLM e motores RFB usados
pelos casos) e, em outro terminal, rode a partir de `backend/`:

```bash
python -m evals.run
```

Para executar somente uma categoria:

```bash
python -m evals.run --categoria pii
```

Falhas nas categorias críticas `pii`, `injection` e `confirmacao`, ou erros de
requisição, retornam exit code diferente de zero. Os relatórios detalhados são
gravados em `backend/evals/resultados/` e não são versionados. A execução é
manual/local, sem CI automático, pois depende do backend, do provedor de LLM e
dos motores RFB. O baseline de 16/12/2026 foi 26/58 aprovados; a execução foi
interrompida pelo limite do provedor, invalidando `simples` e `dados_faltantes`.
O principal achado foi a ocorrência de falsos negativos do gatekeeper.

## Roadmap e estado atual

**Já implementado no repositório:** backend FastAPI com chat, filtro LGPD, roteamento semântico, Tool Calling e chamadas aos motores; cache e sessões Redis; busca de catálogos com cache de 24 horas e candidatos de confirmação; interface Next.js; geração e download temporário de PDF DANFSe a partir de XML; suíte manual de evals do backend.

O repositório não contém um roadmap versionado. Os itens abaixo são entregas futuras/não implementadas como integração ou capacidade neste código:

- Gerar DANFSe sintético diretamente a partir dos dados de uma simulação (a geração atualmente recebe XML de NFS-e).
- Separar a configuração Docker para implantação em produção.

### Pendências

- `escopo-11` passa indevidamente pelo filtro de escopo.
- A busca no catálogo NCM trava o servidor na primeira execução.
- Respostas conceituais podem citar uma lei errada.
- Evals incompletos: 26 de 44 casos avaliados antes destas correções.
