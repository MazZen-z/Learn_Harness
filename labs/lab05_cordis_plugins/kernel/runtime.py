"""
Lab 05 · Kernel Module 2: ~150 行轻量级 Cordis 风格微内核（RAII 可逆副作用 + 服务接缝级联）

将 Cordis 论文《A Programming Paradigm for Spatiotemporal Composability》的两大支柱
映射为 C++ 系统工程师极其熟悉的底层原语：

1. 时间可组合性（Temporal Composability / Revertible Effects）== C++ RAII Scope Guard：
   - 每个插件在独立的 PluginScope 中挂载；
   - 通过 scope.register_tool() / scope.on() / scope.provide() / scope.effect() 注册的所有能力，
     都会自动往 scope._disposers 压栈对应的反向清理闭包；
   - 插件卸载（scope.dispose() 或退出 with 块）时，按严格 **LIFO 逆序** 撤销全部副作用，
     保证工具表、Hook 表、服务表彻底归零，零幽灵回调、零状态泄漏！

2. 空间可组合性（Spatial Composability / Reactive Coeffects 精简版）== 零悬垂指针级联：
   - 插件通过 scope.provide(service_name, impl) 暴露服务接口，消费者通过 scope.inject(service_name) 声明依赖；
   - 一旦上游 Service Provider 被卸载或热替换，内核自动级联析构所有依赖该服务的下游消费者 Scope，
     绝不留下指向已失效服务的悬垂引用！
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

HookName = Literal[
    "before_model_call",
    "before_tool_call",
    "after_tool_call",
    "on_tool_error",
    "on_event_committed",
]

VALID_HOOKS: frozenset[str] = frozenset(
    {
        "before_model_call",
        "before_tool_call",
        "after_tool_call",
        "on_tool_error",
        "on_event_committed",
    }
)


# =============================================================================
# 5 大标准生命周期接缝的强类型上下文对象（Seams）
# =============================================================================
@dataclass
class ModelCallContext:
    turn: int
    system_prompt: str
    messages: list[dict[str, Any]]
    extra_system_sections: list[str] = field(default_factory=list)


@dataclass
class ToolCallContext:
    turn: int
    tool_call_id: str
    tool_name: str
    arguments_raw: str
    parsed_args: dict[str, Any] | None = None
    blocked: bool = False
    block_reason: str = ""


@dataclass
class ToolResultContext:
    turn: int
    tool_call_id: str
    tool_name: str
    output: str
    is_error: bool
    duration_ms: float


@dataclass
class ToolErrorContext:
    turn: int
    tool_call_id: str
    tool_name: str
    output: str
    should_abort: bool = False
    abort_reason: str = ""


# =============================================================================
# Tool & Hook 元数据定义
# =============================================================================
@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], tuple[str, bool]]
    risk_level: Literal["read_only", "write", "high_risk"] = "read_only"

    def to_wire_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True)
class _HookEntry:
    owner: str
    priority: int
    order: int
    handler: Callable[[Any], None]


# =============================================================================
# PluginScope: C++ RAII Scope Guard 链（构造/挂载压栈，析构 LIFO 逆序反注册）
# =============================================================================
class PluginScope:
    def __init__(self, kernel: AgentKernel, name: str, parent: PluginScope | None = None) -> None:
        self.kernel = kernel
        self.name = name
        self.parent = parent
        self._disposers: list[tuple[str, Callable[[], None]]] = []
        self._children: list[PluginScope] = []
        self._disposed: bool = False

    @property
    def disposed(self) -> bool:
        return self._disposed

    def effect(self, label: str, cleanup: Callable[[], None]) -> Callable[[], None]:
        """Cordis ctx.effect() 等价原语：登记任意可逆副作用清理函数。"""
        if self._disposed:
            raise RuntimeError(f"Cannot register effect '{label}' on disposed scope '{self.name}'")
        self._disposers.append((label, cleanup))
        return cleanup

    def register_tool(self, spec: ToolSpec) -> None:
        self.kernel._add_tool(spec, owner=self.name)
        self.effect(
            f"unregister_tool:{spec.name}",
            lambda: self.kernel._remove_tool(spec.name, owner=self.name),
        )

    def on(self, hook: HookName, handler: Callable[[Any], None], priority: int = 100) -> None:
        entry = self.kernel._add_hook(hook, handler, owner=self.name, priority=priority)
        self.effect(
            f"remove_hook:{hook}",
            lambda: self.kernel._remove_hook(hook, entry),
        )

    def provide(self, service_name: str, service_impl: Any) -> None:
        """Cordis Service Provider：注册命名服务；卸载时自动级联清理所有依赖它的消费者 Scope。"""
        self.kernel._provide_service(service_name, service_impl, owner_scope=self)
        self.effect(
            f"revoke_service:{service_name}",
            lambda: self.kernel._revoke_service(service_name, owner_scope=self),
        )

    def inject(self, service_name: str) -> Any:
        """Cordis Service Consumer（空间可组合）：声明依赖某服务并绑定级联卸载边。"""
        return self.kernel._inject_service(service_name, consumer_scope=self)

    def fork(self, child_name: str) -> PluginScope:
        """创建嵌套子作用域（父卸载时子必先卸载，严格匹配树形生命周期）。"""
        child = PluginScope(self.kernel, child_name, parent=self)
        self._children.append(child)
        return child

    def dispose(self) -> None:
        """幂等 LIFO 逆序析构（C++ ~ScopeGuard 语义）：先析构子作用域，再逆序撤销本层副作用。"""
        if self._disposed:
            return
        self._disposed = True
        self.kernel.lifecycle_log.append(f"dispose:start:{self.name}")

        # 1. 先按逆序卸载全部子作用域
        for child in reversed(list(self._children)):
            child.dispose()
        self._children.clear()

        # 2. 按严格 LIFO 逆序撤销本作用域登记的全部副作用
        while self._disposers:
            label, fn = self._disposers.pop()
            try:
                fn()
                self.kernel.lifecycle_log.append(f"teardown:{self.name}:{label}")
            except Exception as e:
                self.kernel.lifecycle_log.append(f"teardown_error:{self.name}:{label}:{e}")

        self.kernel._unregister_scope(self)
        self.kernel.lifecycle_log.append(f"dispose:end:{self.name}")

    def __enter__(self) -> PluginScope:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.dispose()


PluginFactory = Callable[[PluginScope], None]


# =============================================================================
# AgentKernel: 极薄插件运行时容器（零业务逻辑）
# =============================================================================
class AgentKernel:
    def __init__(self) -> None:
        self._tools: dict[str, tuple[str, ToolSpec]] = {}
        self._hooks: dict[str, list[_HookEntry]] = {h: [] for h in VALID_HOOKS}
        self._services: dict[str, tuple[PluginScope, Any]] = {}
        self._service_dependents: dict[str, list[PluginScope]] = {}
        self._scopes: dict[str, PluginScope] = {}
        self._hook_counter: int = 0
        self.lifecycle_log: list[str] = []

    def mount(self, name: str, plugin_fn: PluginFactory) -> PluginScope:
        """挂载一个插件；若插件初始化中途抛异常，自动回滚已注册的部分副作用（强异常安全！）。"""
        if name in self._scopes:
            raise ValueError(f"Plugin '{name}' is already mounted")
        scope = PluginScope(self, name)
        self._scopes[name] = scope
        self.lifecycle_log.append(f"mount:start:{name}")
        try:
            plugin_fn(scope)
        except Exception:
            # 强异常安全保证（Strong Exception Guarantee）：挂载失败零残留回滚！
            scope.dispose()
            raise
        self.lifecycle_log.append(f"mount:end:{name}")
        return scope

    def dispose_all(self) -> None:
        """按挂载的 LIFO 逆序卸载全部插件。"""
        for scope in reversed(list(self._scopes.values())):
            scope.dispose()

    # -- 只读自省快照（供测试、监控与可视化验证零泄漏） --
    @property
    def active_plugins(self) -> list[str]:
        return list(self._scopes.keys())

    @property
    def tool_names(self) -> list[str]:
        return list(self._tools.keys())

    @property
    def service_names(self) -> list[str]:
        return list(self._services.keys())

    def hook_count(self, hook: HookName | None = None) -> int:
        if hook is not None:
            return len(self._hooks[hook])
        return sum(len(entries) for entries in self._hooks.values())

    def get_tool(self, name: str) -> ToolSpec | None:
        pair = self._tools.get(name)
        return pair[1] if pair else None

    def wire_tool_schemas(self) -> list[dict[str, Any]]:
        return [spec.to_wire_schema() for _, spec in self._tools.values()]

    # -- 5 大标准生命周期接缝触发器 --
    def emit_hook(self, hook: HookName, ctx: Any) -> Any:
        # 迭代快照，防止钩子内部触发动态卸载导致迭代失效
        entries = sorted(self._hooks[hook], key=lambda e: (e.priority, e.order))
        for entry in entries:
            entry.handler(ctx)
        return ctx

    def dispatch_tool(self, name: str, raw_arguments: str) -> tuple[str, bool, float]:
        t0 = time.perf_counter()
        spec = self.get_tool(name)
        if spec is None:
            return (
                f"ERROR: Unknown tool '{name}'. Active tools: {self.tool_names}",
                True,
                round((time.perf_counter() - t0) * 1000, 1),
            )
        try:
            args = json.loads(raw_arguments) if raw_arguments.strip() else {}
            if not isinstance(args, dict):
                return (
                    f"ERROR: Tool arguments must be a JSON object, got {type(args).__name__}.",
                    True,
                    round((time.perf_counter() - t0) * 1000, 1),
                )
        except json.JSONDecodeError as e:
            return (
                f"ERROR: Invalid JSON arguments for '{name}': {e}",
                True,
                round((time.perf_counter() - t0) * 1000, 1),
            )
        try:
            output, is_err = spec.handler(args)
            return output, is_err, round((time.perf_counter() - t0) * 1000, 1)
        except Exception as e:
            return (
                f"ERROR executing '{name}': {type(e).__name__}: {e}",
                True,
                round((time.perf_counter() - t0) * 1000, 1),
            )

    # -- 内部注册表操作（仅由 PluginScope 驱动） --
    def _add_tool(self, spec: ToolSpec, owner: str) -> None:
        if spec.name in self._tools:
            existing_owner = self._tools[spec.name][0]
            raise ValueError(f"Tool '{spec.name}' already registered by '{existing_owner}'")
        self._tools[spec.name] = (owner, spec)

    def _remove_tool(self, name: str, owner: str) -> None:
        pair = self._tools.get(name)
        if pair and pair[0] == owner:
            del self._tools[name]

    def _add_hook(
        self,
        hook: HookName,
        handler: Callable[[Any], None],
        owner: str,
        priority: int,
    ) -> _HookEntry:
        if hook not in VALID_HOOKS:
            raise ValueError(f"Unknown lifecycle hook: '{hook}'")
        self._hook_counter += 1
        entry = _HookEntry(owner=owner, priority=priority, order=self._hook_counter, handler=handler)
        self._hooks[hook].append(entry)
        return entry

    def _remove_hook(self, hook: HookName, entry: _HookEntry) -> None:
        entries = self._hooks[hook]
        if entry in entries:
            entries.remove(entry)

    def _provide_service(self, service_name: str, impl: Any, owner_scope: PluginScope) -> None:
        if service_name in self._services:
            raise ValueError(f"Service '{service_name}' already provided by '{self._services[service_name][0].name}'")
        self._services[service_name] = (owner_scope, impl)
        self._service_dependents.setdefault(service_name, [])

    def _inject_service(self, service_name: str, consumer_scope: PluginScope) -> Any:
        pair = self._services.get(service_name)
        if pair is None:
            raise KeyError(
                f"Plugin '{consumer_scope.name}' requires missing service '{service_name}'. "
                f"Available services: {self.service_names}"
            )
        deps = self._service_dependents.setdefault(service_name, [])
        if consumer_scope not in deps:
            deps.append(consumer_scope)
            consumer_scope.effect(
                f"detach_dep:{service_name}",
                lambda: deps.remove(consumer_scope) if consumer_scope in deps else None,
            )
        return pair[1]

    def _revoke_service(self, service_name: str, owner_scope: PluginScope) -> None:
        pair = self._services.get(service_name)
        if not pair or pair[0] is not owner_scope:
            return
        # 空间可组合关键保护：先级联析构所有依赖本服务的消费者，消除悬垂引用！
        dependents = list(self._service_dependents.get(service_name, []))
        for dep_scope in reversed(dependents):
            if not dep_scope.disposed:
                self.lifecycle_log.append(
                    f"cascade_dispose:{service_name}:{owner_scope.name}->{dep_scope.name}"
                )
                dep_scope.dispose()
        self._service_dependents.pop(service_name, None)
        del self._services[service_name]

    def _unregister_scope(self, scope: PluginScope) -> None:
        if self._scopes.get(scope.name) is scope:
            del self._scopes[scope.name]
