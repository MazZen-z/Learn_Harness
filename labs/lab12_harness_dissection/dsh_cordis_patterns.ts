/**
 * Lab 12 · Module 2: DeepSeek Harness (`dsh`) / Cordis 核心运行时白盒拆解原型
 *
 * 完整还原 `dsh` + Cordis 的 3 大核心工程原语：
 *   1. 时空可组合微内核（Spatiotemporal Cordis Context）：
 *      - 强类型 `ServiceMap` + `provide(name, impl)`；
 *      - 真正的响应式空间依赖 `ctx.inject(["svcA", "svcB"], setup)`：
 *          * 上游服务尚未就绪时插件处于挂起等待态；一旦全部上游就绪自动激活！
 *          * 任意上游服务被卸载或热替换时，所有依赖它的消费者 Scope 立即级联异步 LIFO 析构，
 *            绝不留悬垂引用！
 *   2. 4 层声明式配置补丁栈（Layer 1 Profile -> Layer 2 Base -> Layer 3 Genome -> Layer 4 Runtime）；
 *   3. "Model-Visible Means Logged"（`dsh-session-projection`）：
 *      - 单一不可变 Append-Only EventLog；
 *      - 纯函数多模型投影引擎：同一份事件流确定性投影成
 *        DeepSeek Wire 格式（保 `reasoning_content` + 冻结前缀）或
 *        Anthropic Wire 格式（注入显式 `cache_control: { type: "ephemeral" }` 断点）！
 */

export type AsyncCleanup = () => void | Promise<void>;

export class CordisScope<TServices extends Record<string, unknown>> {
  private readonly disposers: Array<{ label: string; fn: AsyncCleanup }> = [];
  private readonly children = new Set<CordisScope<TServices>>();
  private disposed = false;

  constructor(
    public readonly ctx: CordisContext<TServices>,
    public readonly name: string,
    private readonly parent?: CordisScope<TServices>,
  ) {}

  get isDisposed(): boolean {
    return this.disposed;
  }

  effect(label: string, fn: AsyncCleanup): void {
    if (this.disposed) {
      throw new Error(`Cannot register effect '${label}' on disposed scope '${this.name}'`);
    }
    this.disposers.push({ label, fn });
  }

  fork(childName: string): CordisScope<TServices> {
    const child = new CordisScope(this.ctx, childName, this);
    this.children.add(child);
    return child;
  }

  provide<K extends keyof TServices & string>(key: K, impl: TServices[K]): void {
    this.ctx._registerService(key, impl, this);
    this.effect(`revoke_service:${key}`, async () => {
      await this.ctx._revokeService(key, this);
    });
  }

  async dispose(): Promise<void> {
    if (this.disposed) return;
    this.disposed = true;
    this.ctx.lifecycleLog.push(`dispose:start:${this.name}`);

    // 1. 子作用域逆序先析构
    for (const child of Array.from(this.children).reverse()) {
      await child.dispose();
    }
    this.children.clear();

    // 2. 本层副作用严格 LIFO 异步析构
    while (this.disposers.length > 0) {
      const entry = this.disposers.pop()!;
      await entry.fn();
      this.ctx.lifecycleLog.push(`teardown:${this.name}:${entry.label}`);
    }

    this.parent?.children.delete(this);
    this.ctx._forgetScope(this);
    this.ctx.lifecycleLog.push(`dispose:end:${this.name}`);
  }
}

interface ReactiveConsumer<TServices extends Record<string, unknown>> {
  name: string;
  deps: ReadonlyArray<keyof TServices & string>;
  setup: (scope: CordisScope<TServices>, services: Partial<TServices>) => void | Promise<void>;
  activeScope: CordisScope<TServices> | null;
}

export class CordisContext<TServices extends Record<string, unknown>> {
  private readonly services = new Map<string, { owner: CordisScope<TServices>; impl: unknown }>();
  private readonly scopes = new Set<CordisScope<TServices>>();
  private readonly consumers: ReactiveConsumer<TServices>[] = [];
  public readonly lifecycleLog: string[] = [];

  async plugin(
    name: string,
    setup: (scope: CordisScope<TServices>) => void | Promise<void>,
  ): Promise<CordisScope<TServices>> {
    const scope = new CordisScope(this, name);
    this.scopes.add(scope);
    this.lifecycleLog.push(`plugin:mount:${name}`);
    try {
      await setup(scope);
      await this._reconcileConsumers();
    } catch (err) {
      await scope.dispose();
      throw err;
    }
    return scope;
  }

  /**
   * 真正的 Cordis 响应式空间注入：
   *   - 只有当 deps 全部可用时才自动挂载；
   *   - 一旦任意上游依赖被卸载（revoke），立即级联析构该消费者！
   */
  async inject<const K extends ReadonlyArray<keyof TServices & string>>(
    name: string,
    deps: K,
    setup: (scope: CordisScope<TServices>, services: Pick<TServices, K[number]>) => void | Promise<void>,
  ): Promise<void> {
    const consumer: ReactiveConsumer<TServices> = {
      name,
      deps,
      setup: setup as ReactiveConsumer<TServices>["setup"],
      activeScope: null,
    };
    this.consumers.push(consumer);
    await this._reconcileConsumers();
  }

  getService<K extends keyof TServices & string>(key: K): TServices[K] | undefined {
    return this.services.get(key)?.impl as TServices[K] | undefined;
  }

  get activeServiceNames(): string[] {
    return Array.from(this.services.keys());
  }

  get activeConsumerNames(): string[] {
    return this.consumers.filter((c) => c.activeScope && !c.activeScope.isDisposed).map((c) => c.name);
  }

  async disposeAll(): Promise<void> {
    for (const consumer of [...this.consumers].reverse()) {
      if (consumer.activeScope) {
        await consumer.activeScope.dispose();
        consumer.activeScope = null;
      }
    }
    for (const scope of Array.from(this.scopes).reverse()) {
      await scope.dispose();
    }
  }

  _registerService(key: string, impl: unknown, owner: CordisScope<TServices>): void {
    if (this.services.has(key)) {
      throw new Error(`Service '${key}' is already provided`);
    }
    this.services.set(key, { owner, impl });
    this.lifecycleLog.push(`service:provide:${key}`);
  }

  async _revokeService(key: string, owner: CordisScope<TServices>): Promise<void> {
    const cur = this.services.get(key);
    if (!cur || cur.owner !== owner) return;
    this.services.delete(key);
    this.lifecycleLog.push(`service:revoke:${key}`);

    // 级联卸载所有依赖该服务的活跃消费者（零悬垂引用！）
    for (const consumer of [...this.consumers].reverse()) {
      if (consumer.activeScope && consumer.deps.includes(key as keyof TServices & string)) {
        this.lifecycleLog.push(`cascade:dispose:${consumer.name}:missing_${key}`);
        const s = consumer.activeScope;
        consumer.activeScope = null;
        await s.dispose();
      }
    }
  }

  _forgetScope(scope: CordisScope<TServices>): void {
    this.scopes.delete(scope);
  }

  private async _reconcileConsumers(): Promise<void> {
    for (const consumer of this.consumers) {
      if (consumer.activeScope && !consumer.activeScope.isDisposed) continue;
      const allReady = consumer.deps.every((d) => this.services.has(d));
      if (!allReady) continue;

      const injected: Partial<TServices> = {};
      for (const d of consumer.deps) {
        injected[d] = this.services.get(d)!.impl as TServices[typeof d];
      }
      const scope = new CordisScope(this, consumer.name);
      this.scopes.add(scope);
      consumer.activeScope = scope;
      this.lifecycleLog.push(`consumer:activate:${consumer.name}`);
      await consumer.setup(scope, injected);
    }
  }
}

// =============================================================================
// 4 层声明式配置补丁栈（dsh Layer 1..4 不可变/可变边界）
// =============================================================================
export interface LayeredHarnessConfig {
  profile: string;
  traceExporterLocked: boolean;
  maxTurns: number;
  enabledPlugins: string[];
  model: string;
}

export function mergeFourLayerConfig(layers: {
  layer1Profile: LayeredHarnessConfig;
  layer2LockedBase: Partial<LayeredHarnessConfig>;
  layer3MutableGenome: Partial<LayeredHarnessConfig>;
  layer4RuntimeCli: Partial<LayeredHarnessConfig>;
}): LayeredHarnessConfig {
  const merged: LayeredHarnessConfig = {
    ...layers.layer1Profile,
    ...layers.layer2LockedBase,
    ...layers.layer3MutableGenome,
    ...layers.layer4RuntimeCli,
    enabledPlugins: Array.from(
      new Set([
        ...layers.layer1Profile.enabledPlugins,
        ...(layers.layer2LockedBase.enabledPlugins ?? []),
        ...(layers.layer3MutableGenome.enabledPlugins ?? []),
        ...(layers.layer4RuntimeCli.enabledPlugins ?? []),
      ]),
    ),
  };
  // 安全不变量：Layer 2 锁死的遥测与审计插件，绝不允许 Layer 3 Genome 静默关闭！
  if (layers.layer2LockedBase.traceExporterLocked === true) {
    merged.traceExporterLocked = true;
  }
  return merged;
}

// =============================================================================
// "Model-Visible Means Logged" -> 纯函数多模型会话投影（dsh-session-projection）
// =============================================================================
export type DshSessionEvent =
  | { seq: number; kind: "session.init"; systemPrompt: string }
  | { seq: number; kind: "user.message"; text: string }
  | {
      seq: number;
      kind: "assistant.turn";
      content: string;
      reasoningContent?: string;
      toolCalls?: Array<{ id: string; name: string; argumentsJson: string }>;
    }
  | { seq: number; kind: "tool.result"; toolCallId: string; toolName: string; output: string; isError: boolean };

export interface DeepSeekWirePayload {
  provider: "deepseek";
  messages: Array<Record<string, unknown>>;
}

export interface AnthropicWirePayload {
  provider: "anthropic";
  system: Array<{ type: "text"; text: string; cache_control?: { type: "ephemeral" } }>;
  messages: Array<{ role: "user" | "assistant"; content: Array<Record<string, unknown>> }>;
}

/**
 * 同一份不可变事件日志，纯函数零副作用投影到 DeepSeek 或 Anthropic 协议帧！
 */
export function projectEventsForDeepSeek(events: readonly DshSessionEvent[]): DeepSeekWirePayload {
  const messages: Array<Record<string, unknown>> = [];
  for (const ev of events) {
    if (ev.kind === "session.init") {
      messages.push({ role: "system", content: ev.systemPrompt });
    } else if (ev.kind === "user.message") {
      messages.push({ role: "user", content: ev.text });
    } else if (ev.kind === "assistant.turn") {
      messages.push({
        role: "assistant",
        content: ev.content,
        ...(ev.reasoningContent !== undefined ? { reasoning_content: ev.reasoningContent } : {}),
        ...(ev.toolCalls && ev.toolCalls.length > 0
          ? {
              tool_calls: ev.toolCalls.map((tc) => ({
                id: tc.id,
                type: "function",
                function: { name: tc.name, arguments: tc.argumentsJson },
              })),
            }
          : {}),
      });
    } else if (ev.kind === "tool.result") {
      messages.push({ role: "tool", tool_call_id: ev.toolCallId, content: ev.output });
    }
  }
  return { provider: "deepseek", messages };
}

export function projectEventsForAnthropic(events: readonly DshSessionEvent[]): AnthropicWirePayload {
  const system: AnthropicWirePayload["system"] = [];
  const messages: AnthropicWirePayload["messages"] = [];

  for (const ev of events) {
    if (ev.kind === "session.init") {
      system.push({
        type: "text",
        text: ev.systemPrompt,
        cache_control: { type: "ephemeral" }, // 显式 Anthropic Prompt Cache 断点！
      });
    } else if (ev.kind === "user.message") {
      messages.push({ role: "user", content: [{ type: "text", text: ev.text }] });
    } else if (ev.kind === "assistant.turn") {
      const blocks: Array<Record<string, unknown>> = [];
      if (ev.content) blocks.push({ type: "text", text: ev.content });
      for (const tc of ev.toolCalls ?? []) {
        blocks.push({
          type: "tool_use",
          id: tc.id,
          name: tc.name,
          input: JSON.parse(tc.argumentsJson),
        });
      }
      messages.push({ role: "assistant", content: blocks });
    } else if (ev.kind === "tool.result") {
      messages.push({
        role: "user",
        content: [
          {
            type: "tool_result",
            tool_use_id: ev.toolCallId,
            content: ev.output,
            is_error: ev.isError,
          },
        ],
      });
    }
  }
  return { provider: "anthropic", system, messages };
}
