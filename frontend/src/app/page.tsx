"use client";

import { FormEvent, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ChatResponse,
  CalculationResult,
  generateDanfsePdf,
  getDanfseDownloadUrl,
  sendChatMessage,
  ToolExecutionSummary,
} from "@/lib/api";

export interface FiscalCandidate {
  label: string;
  description: string;
  confirmation_prompt: string;
}

interface MessageItem {
  id: string;
  role: "user" | "assistant";
  content: string;
  piiRedacted?: number;
  inScope?: boolean;
  toolsUsed?: ToolExecutionSummary[];
  fiscalCandidates?: FiscalCandidate[];
  calculationResult?: CalculationResult | null;
}

type ChatResponseWithCandidates = ChatResponse & {
  fiscal_candidates?: FiscalCandidate[];
};

type JsonRecord = Record<string, unknown>;

function asRecord(value: unknown): JsonRecord | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as JsonRecord)
    : null;
}

function valueAt(record: JsonRecord | null, ...keys: string[]): unknown {
  let value: unknown = record;
  for (const key of keys) {
    const current = asRecord(value);
    if (!current) return undefined;
    value = current[key];
  }
  return value;
}

function displayValue(value: unknown): string {
  return value === null || value === undefined || value === ""
    ? "—"
    : String(value);
}

function displayPercent(value: unknown): string {
  return value === null || value === undefined || value === ""
    ? "—"
    : `${String(value)}%`;
}

function sumAsCurrency(first: unknown, second: unknown): string {
  const left = Number(first);
  const right = Number(second);
  if (!Number.isFinite(left) || !Number.isFinite(right)) return "—";
  return new Intl.NumberFormat("pt-BR", {
    style: "currency",
    currency: "BRL",
  }).format(left + right);
}

function collectScalarFields(
  value: unknown,
  prefix = "",
  fields: Array<[string, string]> = []
): Array<[string, string]> {
  const record = asRecord(value);
  if (record) {
    Object.entries(record).forEach(([key, child]) => {
      if (key !== "memoriaCalculo") {
        collectScalarFields(child, prefix ? `${prefix}.${key}` : key, fields);
      }
    });
  } else if (Array.isArray(value)) {
    value.forEach((child, index) =>
      collectScalarFields(child, `${prefix}[${index}]`, fields)
    );
  } else if (
    prefix &&
    (typeof value === "string" ||
      typeof value === "number" ||
      typeof value === "boolean")
  ) {
    fields.push([prefix, String(value)]);
  }
  return fields;
}

function CalculationResultCard({
  result,
}: {
  result: CalculationResult;
}) {
  const data = asRecord(result.data);
  const objects = Array.isArray(data?.objetos) ? data.objetos : [];

  if (result.tool === "simular_regime_regular") {
    const states = objects
      .map((item) => displayValue(asRecord(item)?.estadoItem))
      .filter((state) => state !== "—");
    const legalRates =
      states.length > 0 && states.every((state) => state === "CALCULADO");

    return (
      <section className="mt-4 rounded-lg border border-emerald-500/30 bg-slate-950/70 p-3">
        <div className="mb-3">
          <span
            className={`inline-flex rounded-full border px-2.5 py-1 text-[11px] font-semibold ${
              legalRates
                ? "border-sky-400/40 bg-sky-500/10 text-sky-300"
                : "border-amber-400/40 bg-amber-500/10 text-amber-200"
            }`}
          >
            {legalRates
              ? "Tabela Legal RFB (2026)"
              : "Cálculo Simulado — Alíquotas Informadas pelo Usuário (2027+)"}
          </span>
        </div>
        {objects.map((rawItem, index) => {
          const item = asRecord(rawItem);
          const calculation = asRecord(
            valueAt(item, "tribCalc", "IBSCBS", "gIBSCBS")
          );
          const cbs = asRecord(calculation?.gCBS);
          const ibsState = asRecord(calculation?.gIBSUF);
          const ibsMunicipal = asRecord(calculation?.gIBSMun);
          const rows = [
            {
              name: "Base de cálculo",
              nominal: "—",
              reduction: "—",
              effective: "—",
              amount: displayValue(calculation?.vBC),
            },
            {
              name: "CBS",
              nominal: displayPercent(cbs?.pCBS),
              reduction: displayPercent(valueAt(cbs, "gRed", "pRedAliq")),
              effective: displayPercent(valueAt(cbs, "gRed", "pAliqEfet")),
              amount: displayValue(cbs?.vCBS),
            },
            {
              name: "IBS Estadual",
              nominal: displayPercent(ibsState?.pIBSUF),
              reduction: displayPercent(
                valueAt(ibsState, "gRed", "pRedAliq")
              ),
              effective: displayPercent(
                valueAt(ibsState, "gRed", "pAliqEfet")
              ),
              amount: displayValue(ibsState?.vIBSUF),
            },
            {
              name: "IBS Municipal",
              nominal: displayPercent(ibsMunicipal?.pIBSMun),
              reduction: displayPercent(
                valueAt(ibsMunicipal, "gRed", "pRedAliq")
              ),
              effective: displayPercent(
                valueAt(ibsMunicipal, "gRed", "pAliqEfet")
              ),
              amount: displayValue(ibsMunicipal?.vIBSMun),
            },
          ];

          return (
            <div key={index} className="mb-3 last:mb-0">
              <p className="mb-1.5 text-[11px] font-medium text-slate-300">
                Item {displayValue(item?.nObj ?? index + 1)} ·{" "}
                {displayValue(item?.estadoItem)}
              </p>
              <div className="overflow-x-auto rounded border border-slate-700">
                <table className="min-w-full text-[11px]">
                  <thead className="bg-slate-900 text-emerald-300">
                    <tr>
                      <th className="px-2 py-1.5 text-left">Componente</th>
                      <th className="px-2 py-1.5 text-left">Nominal</th>
                      <th className="px-2 py-1.5 text-left">Redução</th>
                      <th className="px-2 py-1.5 text-left">Efetiva</th>
                      <th className="px-2 py-1.5 text-left">Valor (R$)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((row) => (
                      <tr key={row.name} className="border-t border-slate-700">
                        <td className="px-2 py-1.5">{row.name}</td>
                        <td className="px-2 py-1.5">{row.nominal}</td>
                        <td className="px-2 py-1.5">{row.reduction}</td>
                        <td className="px-2 py-1.5">{row.effective}</td>
                        <td className="px-2 py-1.5">{row.amount}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          );
        })}
        <div className="grid grid-cols-3 gap-2 border-t border-slate-700 pt-2 text-[11px]">
          <p>
            <span className="text-slate-400">Total IBS: </span>
            {displayValue(
              valueAt(data, "total", "tribCalc", "IBSCBSTot", "gIBS", "vIBS")
            )}
          </p>
          <p>
            <span className="text-slate-400">Total CBS: </span>
            {displayValue(
              valueAt(data, "total", "tribCalc", "IBSCBSTot", "gCBS", "vCBS")
            )}
          </p>
          <p>
            <span className="text-slate-400">Soma geral: </span>
            {sumAsCurrency(
              valueAt(data, "total", "tribCalc", "IBSCBSTot", "gIBS", "vIBS"),
              valueAt(data, "total", "tribCalc", "IBSCBSTot", "gCBS", "vCBS")
            )}
          </p>
        </div>
      </section>
    );
  }

  if (result.tool === "simular_simples_nacional") {
    return (
      <section className="mt-4 rounded-lg border border-emerald-500/30 bg-slate-950/70 p-3">
        <span className="inline-flex rounded-full border border-sky-400/40 bg-sky-500/10 px-2.5 py-1 text-[11px] font-semibold text-sky-300">
          Resultado do Motor RFB — Simples Nacional
        </span>
        {objects.map((rawItem, index) => {
          const item = asRecord(rawItem);
          const fields = collectScalarFields(item?.tribCalc);
          return (
            <div key={index} className="mt-3">
              <p className="mb-1 text-[11px] font-medium text-slate-300">
                Item {displayValue(item?.nObj ?? index + 1)} ·{" "}
                {displayValue(item?.estadoItem)}
              </p>
              <div className="overflow-x-auto rounded border border-slate-700">
                <table className="min-w-full text-[11px]">
                  <tbody>
                    {fields.map(([name, value]) => (
                      <tr key={name} className="border-t border-slate-700">
                        <th className="px-2 py-1.5 text-left font-medium text-emerald-300">
                          {name}
                        </th>
                        <td className="px-2 py-1.5">{value}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          );
        })}
        {data?.total !== undefined && data.total !== null ? (
          <div className="mt-3 overflow-x-auto rounded border border-slate-700">
            <table className="min-w-full text-[11px]">
              <tbody>
                {collectScalarFields(data.total).map(([name, value]) => (
                  <tr key={name} className="border-t border-slate-700">
                    <th className="px-2 py-1.5 text-left font-medium text-emerald-300">
                      Total · {name}
                    </th>
                    <td className="px-2 py-1.5">{value}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>
    );
  }

  return null;
}

const SAMPLE_PROMPTS = [
  "Quero simular uma venda de curso online de R$ 1.200,00 no Regime Regular em São Paulo/SP (IBGE 3550308) na data 2027-03-10.",
  "Simule uma venda de curso online (NBS 122011200, CST 200, cClassTrib 200028) de R$ 1.200,00 no Regime Regular em São Paulo/SP (IBGE 3550308) na data 2027-03-10.",
  "Quero simular uma prestação de serviço de R$ 850,00 no Simples Nacional (CRT 1, atividade 01, cClassTrib 000001) em 2027-03-15.",
  "Simule curso de R$ 500,00 no Regime Regular em SP para o CPF 123.456.789-00 e email cliente@teste.com.",
];

export default function HomePage() {
  const [messages, setMessages] = useState<MessageItem[]>([]);
  const [input, setInput] = useState("");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Estado do painel DANFSe
  const [xmlInput, setXmlInput] = useState("");
  const [danfseLoading, setDanfseLoading] = useState(false);
  const [danfseUrl, setDanfseUrl] = useState<string | null>(null);
  const [danfseError, setDanfseError] = useState<string | null>(null);

  async function handleSend(textToSend?: string) {
    const query = (textToSend ?? input).trim();
    if (!query || loading) return;

    setError(null);
    setInput("");
    const userMsg: MessageItem = {
      id: crypto.randomUUID(),
      role: "user",
      content: query,
    };
    setMessages((prev) => [...prev, userMsg]);
    setLoading(true);

    try {
      const res = (await sendChatMessage(
        query,
        sessionId
      )) as ChatResponseWithCandidates;
      setSessionId(res.session_id);
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: res.reply,
          piiRedacted: res.pii_redacted_count,
          inScope: res.in_scope,
          toolsUsed: res.tools_used,
          fiscalCandidates: res.fiscal_candidates,
          calculationResult: res.calculation_result,
        },
      ]);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Erro inesperado ao consultar o agente."
      );
    } finally {
      setLoading(false);
    }
  }

  function handleFormSubmit(e: FormEvent) {
    e.preventDefault();
    void handleSend();
  }

  function handleResetSession() {
    setSessionId(null);
    setMessages([]);
    setError(null);
  }

  async function handleGenerateDanfse(e: FormEvent) {
    e.preventDefault();
    if (!xmlInput.trim() || danfseLoading) return;

    setDanfseError(null);
    setDanfseUrl(null);
    setDanfseLoading(true);

    try {
      const res = await generateDanfsePdf(xmlInput.trim(), true);
      setDanfseUrl(getDanfseDownloadUrl(res.download_url));
    } catch (err) {
      setDanfseError(
        err instanceof Error ? err.message : "Falha ao gerar PDF."
      );
    } finally {
      setDanfseLoading(false);
    }
  }

  const lastAssistant = [...messages]
    .reverse()
    .find((m) => m.role === "assistant");

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      {/* Cabeçalho + Aviso Legal */}
      <header className="border-b border-slate-800 bg-slate-900/80 px-6 py-4">
        <div className="max-w-7xl mx-auto flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
          <div>
            <h1 className="text-lg font-semibold tracking-tight text-emerald-400">
              Agente de Simulação Tributária — RTC (LC 214/2025)
            </h1>
            <p className="text-xs text-slate-400">
              Orquestração Determinística • Motores Oficiais RFB (CBS, IBS, IS &
              DANFSe)
            </p>
          </div>
          <span className="inline-flex items-center rounded-md bg-amber-500/10 border border-amber-500/30 px-3 py-1 text-xs text-amber-300">
            Ambiente de Simulação — Sem validade jurídica ou fiscal
          </span>
        </div>
      </header>

      {/* Grid Principal */}
      <main className="flex-1 max-w-7xl w-full mx-auto p-6 grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Coluna Esquerda: Chat */}
        <section className="lg:col-span-7 flex flex-col bg-slate-900 border border-slate-800 rounded-xl overflow-hidden">
          <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between">
            <span className="text-xs font-medium text-slate-300">
              Sessão Efêmera (Redis TTL):{" "}
              <code className="text-emerald-400">
                {sessionId ? sessionId.slice(0, 12) : "nova"}
              </code>
            </span>
            <button
              type="button"
              onClick={handleResetSession}
              className="text-xs text-slate-400 hover:text-slate-200 underline"
            >
              Nova simulação
            </button>
          </div>

          {/* Lista de Mensagens */}
          <div className="flex-1 p-4 space-y-4 overflow-y-auto max-h-[540px]">
            {messages.length === 0 && (
              <div className="space-y-3 py-6">
                <p className="text-sm text-slate-400">
                  Descreva uma operação comercial ou de serviço para simular
                  CBS, IBS e Imposto Seletivo, ou teste um dos cenários abaixo:
                </p>
                <div className="space-y-2">
                  {SAMPLE_PROMPTS.map((sample, idx) => (
                    <button
                      key={idx}
                      type="button"
                      onClick={() => void handleSend(sample)}
                      className="w-full text-left text-xs p-3 rounded-lg bg-slate-800/70 hover:bg-slate-800 border border-slate-700/70 text-slate-300 transition"
                    >
                      {sample}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {messages.map((msg, idx) => (
              <div
                key={msg.id}
                className={`flex flex-col ${
                  msg.role === "user" ? "items-end" : "items-start"
                }`}
              >
                <div
                  className={`max-w-[88%] rounded-xl px-4 py-3 text-sm ${
                    msg.role === "user"
                      ? "bg-emerald-600 text-white whitespace-pre-wrap"
                      : "bg-slate-800 text-slate-100 border border-slate-700"
                  }`}
                >
                  {msg.role === "user" ? (
                    msg.content
                  ) : (
                    <ReactMarkdown
                      remarkPlugins={[remarkGfm]}
                      disallowedElements={[
                        "img",
                        "iframe",
                        "script",
                        "object",
                        "embed",
                      ]}
                      unwrapDisallowed={true}
                      urlTransform={(url) => {
                        try {
                          const parsedUrl = new URL(url);
                          if (
                            parsedUrl.protocol === "https:" &&
                            !parsedUrl.username &&
                            !parsedUrl.password
                          ) {
                            return parsedUrl.toString();
                          }
                        } catch {
                          return "";
                        }
                        return "";
                      }}
                      components={{
                        table: ({ children }) => (
                          <div className="my-2.5 overflow-x-auto rounded-lg border border-slate-700">
                            <table className="min-w-full divide-y divide-slate-700 text-xs">
                              {children}
                            </table>
                          </div>
                        ),
                        thead: ({ children }) => (
                          <thead className="bg-slate-900/90">{children}</thead>
                        ),
                        th: ({ children }) => (
                          <th className="px-3 py-2 text-left font-semibold text-emerald-300">
                            {children}
                          </th>
                        ),
                        td: ({ children }) => (
                          <td className="px-3 py-2 border-t border-slate-700/70 text-slate-200 align-top">
                            {children}
                          </td>
                        ),
                        ul: ({ children }) => (
                          <ul className="list-disc pl-5 my-1.5 space-y-1">
                            {children}
                          </ul>
                        ),
                        ol: ({ children }) => (
                          <ol className="list-decimal pl-5 my-1.5 space-y-1">
                            {children}
                          </ol>
                        ),
                        strong: ({ children }) => (
                          <strong className="font-semibold text-emerald-300">
                            {children}
                          </strong>
                        ),
                        code: ({ children }) => (
                          <code className="px-1.5 py-0.5 rounded bg-slate-900 text-emerald-300 font-mono text-xs">
                            {children}
                          </code>
                        ),
                        blockquote: ({ children }) => (
                          <blockquote className="my-2 border-l-2 border-amber-400 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-200 rounded-r">
                            {children}
                          </blockquote>
                        ),
                        p: ({ children }) => (
                          <p className="mb-2 last:mb-0 leading-relaxed">
                            {children}
                          </p>
                        ),
                      }}
                    >
                      {msg.content}
                    </ReactMarkdown>
                  )}
                  {msg.role === "assistant" && msg.calculationResult && (
                    <CalculationResultCard result={msg.calculationResult} />
                  )}
                </div>

                {/* Ações Rápidas de Confirmação (Human-in-the-Loop) */}
                {msg.role === "assistant" &&
                  idx === messages.length - 1 &&
                  msg.fiscalCandidates &&
                  msg.fiscalCandidates.length > 0 && (
                    <div className="mt-2 max-w-[88%] w-full space-y-1.5">
                      <p className="text-[11px] font-medium text-amber-300">
                        Selecione o enquadramento oficial para confirmar o
                        cálculo:
                      </p>
                      <div className="flex flex-col gap-1.5">
                        {msg.fiscalCandidates.map((cand, cIdx) => (
                          <button
                            key={cIdx}
                            type="button"
                            disabled={loading}
                            onClick={() =>
                              void handleSend(cand.confirmation_prompt)
                            }
                            className="text-left p-2.5 rounded-lg bg-slate-900 hover:bg-emerald-950/60 border border-emerald-500/40 hover:border-emerald-400 transition disabled:opacity-50"
                          >
                            <div className="text-xs font-mono font-semibold text-emerald-300">
                              Confirmar {cand.label}
                            </div>
                            <div className="text-[11px] text-slate-300 line-clamp-2 mt-0.5">
                              {cand.description}
                            </div>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                {msg.role === "assistant" && (
                  <div className="flex flex-wrap gap-2 mt-1.5 text-[11px]">
                    {typeof msg.piiRedacted === "number" &&
                      msg.piiRedacted > 0 && (
                        <span className="px-2 py-0.5 rounded bg-sky-500/15 text-sky-300 border border-sky-500/30">
                          LGPD: {msg.piiRedacted} dado(s) mascarado(s)
                        </span>
                      )}
                    {msg.inScope === false && (
                      <span className="px-2 py-0.5 rounded bg-rose-500/15 text-rose-300 border border-rose-500/30">
                        Bloqueado pelo Gatekeeper Semântico
                      </span>
                    )}
                    {msg.toolsUsed?.map((t, i) => (
                      <span
                        key={i}
                        className="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                      >
                        Motor RFB: {t.tool} ({t.status})
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}

            {loading && (
              <div className="text-xs text-slate-400 animate-pulse">
                Consultando orquestrador e motores da Receita Federal...
              </div>
            )}

            {error && (
              <div className="p-3 rounded-lg bg-rose-950/60 border border-rose-700 text-xs text-rose-200">
                {error}
              </div>
            )}
          </div>

          {/* Formulário de Envio */}
          <form
            onSubmit={handleFormSubmit}
            className="p-3 border-t border-slate-800 flex gap-2"
          >
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              maxLength={1500}
              placeholder="Ex: Simule venda de mentoria de R$ 1.500 no Simples Nacional..."
              className="flex-1 bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:outline-none focus:border-emerald-500"
            />
            <button
              type="submit"
              disabled={loading || !input.trim()}
              className="px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-40 text-sm font-medium text-white transition"
            >
              Simular
            </button>
          </form>
        </section>

        {/* Coluna Direita: Telemetria & Gerador DANFSe */}
        <aside className="lg:col-span-5 space-y-6">
          {/* Card de Auditoria */}
          <div className="bg-slate-900 border border-slate-800 rounded-xl p-4 space-y-3">
            <h2 className="text-sm font-semibold text-slate-200">
              Auditoria da Última Resposta
            </h2>
            {lastAssistant ? (
              <dl className="grid grid-cols-2 gap-3 text-xs">
                <div className="bg-slate-950 p-3 rounded-lg border border-slate-800">
                  <dt className="text-slate-400">Escopo Tributário</dt>
                  <dd className="mt-1 font-medium text-emerald-400">
                    {lastAssistant.inScope
                      ? "Validado (MiniLM-L12)"
                      : "Fora de Escopo"}
                  </dd>
                </div>
                <div className="bg-slate-950 p-3 rounded-lg border border-slate-800">
                  <dt className="text-slate-400">PII Mascarado (LGPD)</dt>
                  <dd className="mt-1 font-medium text-sky-400">
                    {lastAssistant.piiRedacted ?? 0} ocorrência(s)
                  </dd>
                </div>
                <div className="col-span-2 bg-slate-950 p-3 rounded-lg border border-slate-800">
                  <dt className="text-slate-400">Motores RFB Acionados</dt>
                  <dd className="mt-1 font-mono text-slate-200">
                    {lastAssistant.toolsUsed &&
                    lastAssistant.toolsUsed.length > 0
                      ? lastAssistant.toolsUsed
                          .map((t) => `${t.tool} [${t.status}]`)
                          .join(", ")
                      : "Nenhum cálculo executado nesta rodada"}
                  </dd>
                </div>
              </dl>
            ) : (
              <p className="text-xs text-slate-400">
                Envie uma simulação no chat para inspecionar o roteamento
                semântico, a anonimização LGPD e as chamadas aos contêineres da
                Receita Federal.
              </p>
            )}
          </div>

          {/* Card Gerador DANFSe (Motor Go) */}
          <div className="bg-slate-900 border border-slate-800 rounded-xl p-4 space-y-3">
            <div>
              <h2 className="text-sm font-semibold text-slate-200">
                Prévia de DANFSe (Motor Oficial Go)
              </h2>
              <p className="text-xs text-slate-400 mt-0.5">
                Cole o XML de uma NFS-e para renderizar o PDF temporário via{" "}
                <code>calculadora-rtc-gerador-danfse</code>.
              </p>
            </div>

            <form onSubmit={handleGenerateDanfse} className="space-y-3">
              <textarea
                rows={5}
                value={xmlInput}
                onChange={(e) => setXmlInput(e.target.value)}
                placeholder="<NFSe>...</NFSe>"
                className="w-full bg-slate-950 border border-slate-700 rounded-lg p-2.5 text-xs font-mono text-slate-200 placeholder-slate-600 focus:outline-none focus:border-emerald-500"
              />
              <button
                type="submit"
                disabled={danfseLoading || !xmlInput.trim()}
                className="w-full py-2 rounded-lg bg-slate-800 hover:bg-slate-700 disabled:opacity-40 border border-slate-700 text-xs font-medium text-slate-100 transition"
              >
                {danfseLoading ? "Renderizando PDF..." : "Gerar PDF DANFSe"}
              </button>
            </form>

            {danfseError && (
              <p className="text-xs text-rose-300 bg-rose-950/50 border border-rose-800 rounded p-2">
                {danfseError}
              </p>
            )}

            {danfseUrl && (
              <a
                href={danfseUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="block text-center py-2 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 border border-emerald-500/40 text-xs font-medium text-emerald-300"
              >
                Baixar PDF Gerado (expira em 10 min)
              </a>
            )}
          </div>
        </aside>
      </main>
    </div>
  );
}