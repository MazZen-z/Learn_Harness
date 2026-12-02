/**
 * Lab 10 · Module 1: 零原生 C++ 编译依赖的 LangGraph.js SQLite Checkpointer
 *
 * 直接基于 Node 22 内置 `node:sqlite` (`DatabaseSync`) 实现完整的
 * `BaseCheckpointSaver` 契约，避免 Windows 上 `better-sqlite3` 的 node-gyp 编译坑，
 * 同时白盒吃透 LangGraph 持久化状态机的全部底层表结构与排序不变量：
 *   1. WAL 模式防崩溃损坏（`PRAGMA journal_mode = WAL`）；
 *   2. 双表结构：`checkpoints`（状态快照 + 父指针链）与 `checkpoint_writes`（超步中间写入）；
 *   3. 严格遵循 LangGraph v1 的 `compareWritesSortKeys(writesSortKey(task_path, task_id, idx))`
 *      恢复 `pendingWrites`，保证顺序敏感 Reducer 跨进程重放 100% 一致！
 */

import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import type { RunnableConfig } from "@langchain/core/runnables";
import {
  BaseCheckpointSaver,
  WRITES_IDX_MAP,
  compareWritesSortKeys,
  writesSortKey,
  type ChannelVersions,
  type Checkpoint,
  type CheckpointListOptions,
  type CheckpointMetadata,
  type CheckpointPendingWrite,
  type CheckpointTuple,
  type PendingWrite,
  type SerializerProtocol,
} from "@langchain/langgraph-checkpoint";

interface CheckpointRow {
  thread_id: string;
  checkpoint_ns: string;
  checkpoint_id: string;
  parent_checkpoint_id: string | null;
  type: string;
  checkpoint: Uint8Array;
  metadata_type: string;
  metadata: Uint8Array;
}

interface WriteRow {
  task_id: string;
  idx: number;
  channel: string;
  type: string;
  value: Uint8Array;
  task_path: string;
}

export class NodeSqliteSaver extends BaseCheckpointSaver {
  private readonly db: DatabaseSync;
  public readonly dbPath: string;
  private closed = false;

  constructor(dbPath: string, serde?: SerializerProtocol) {
    super(serde);
    this.dbPath = dbPath;
    if (dbPath !== ":memory:") {
      fs.mkdirSync(path.dirname(path.resolve(dbPath)), { recursive: true });
    }
    this.db = new DatabaseSync(dbPath);
    this.setupSchema();
  }

  private setupSchema(): void {
    this.db.exec(`
      PRAGMA journal_mode = WAL;
      PRAGMA synchronous = NORMAL;

      CREATE TABLE IF NOT EXISTS checkpoints (
        thread_id TEXT NOT NULL,
        checkpoint_ns TEXT NOT NULL DEFAULT '',
        checkpoint_id TEXT NOT NULL,
        parent_checkpoint_id TEXT,
        type TEXT NOT NULL,
        checkpoint BLOB NOT NULL,
        metadata_type TEXT NOT NULL,
        metadata BLOB NOT NULL,
        PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
      );

      CREATE TABLE IF NOT EXISTS checkpoint_writes (
        thread_id TEXT NOT NULL,
        checkpoint_ns TEXT NOT NULL DEFAULT '',
        checkpoint_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        idx INTEGER NOT NULL,
        channel TEXT NOT NULL,
        type TEXT NOT NULL,
        value BLOB NOT NULL,
        task_path TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
      );
    `);
  }

  private async loadPendingWrites(
    threadId: string,
    checkpointNs: string,
    checkpointId: string,
  ): Promise<CheckpointPendingWrite[]> {
    const stmt = this.db.prepare(
      `SELECT task_id, idx, channel, type, value, task_path
       FROM checkpoint_writes
       WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?`,
    );
    const rows = stmt.all(threadId, checkpointNs, checkpointId) as unknown as WriteRow[];
    rows.sort((a, b) =>
      compareWritesSortKeys(
        writesSortKey(a.task_path ?? "", a.task_id, a.idx),
        writesSortKey(b.task_path ?? "", b.task_id, b.idx),
      ),
    );
    const result: CheckpointPendingWrite[] = [];
    for (const row of rows) {
      const value = await this.serde.loadsTyped(row.type, row.value);
      result.push([row.task_id, row.channel, value]);
    }
    return result;
  }

  private async rowToTuple(row: CheckpointRow): Promise<CheckpointTuple> {
    const checkpoint = (await this.serde.loadsTyped(row.type, row.checkpoint)) as Checkpoint;
    const metadata = (await this.serde.loadsTyped(
      row.metadata_type,
      row.metadata,
    )) as CheckpointMetadata;
    const pendingWrites = await this.loadPendingWrites(
      row.thread_id,
      row.checkpoint_ns,
      row.checkpoint_id,
    );
    return {
      config: {
        configurable: {
          thread_id: row.thread_id,
          checkpoint_ns: row.checkpoint_ns,
          checkpoint_id: row.checkpoint_id,
        },
      },
      checkpoint,
      metadata,
      parentConfig: row.parent_checkpoint_id
        ? {
            configurable: {
              thread_id: row.thread_id,
              checkpoint_ns: row.checkpoint_ns,
              checkpoint_id: row.parent_checkpoint_id,
            },
          }
        : undefined,
      pendingWrites,
    };
  }

  async getTuple(config: RunnableConfig): Promise<CheckpointTuple | undefined> {
    const threadId = config.configurable?.thread_id as string | undefined;
    if (!threadId) return undefined;
    const checkpointNs = (config.configurable?.checkpoint_ns as string | undefined) ?? "";
    const checkpointId = config.configurable?.checkpoint_id as string | undefined;

    const row = (
      checkpointId
        ? this.db
            .prepare(
              `SELECT * FROM checkpoints
               WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?`,
            )
            .get(threadId, checkpointNs, checkpointId)
        : this.db
            .prepare(
              `SELECT * FROM checkpoints
               WHERE thread_id = ? AND checkpoint_ns = ?
               ORDER BY checkpoint_id DESC LIMIT 1`,
            )
            .get(threadId, checkpointNs)
    ) as unknown as CheckpointRow | undefined;

    if (!row) return undefined;
    return this.rowToTuple(row);
  }

  async *list(
    config: RunnableConfig,
    options?: CheckpointListOptions,
  ): AsyncGenerator<CheckpointTuple> {
    const threadId = config.configurable?.thread_id as string | undefined;
    const checkpointNs = config.configurable?.checkpoint_ns as string | undefined;
    const beforeId = options?.before?.configurable?.checkpoint_id as string | undefined;
    const clauses: string[] = [];
    const params: (string | number)[] = [];

    if (threadId !== undefined) {
      clauses.push("thread_id = ?");
      params.push(threadId);
    }
    if (checkpointNs !== undefined) {
      clauses.push("checkpoint_ns = ?");
      params.push(checkpointNs);
    }
    if (beforeId !== undefined) {
      clauses.push("checkpoint_id < ?");
      params.push(beforeId);
    }

    const where = clauses.length > 0 ? `WHERE ${clauses.join(" AND ")}` : "";
    const limitSql = options?.limit !== undefined ? `LIMIT ${Math.max(0, options.limit)}` : "";
    const rows = this.db
      .prepare(`SELECT * FROM checkpoints ${where} ORDER BY checkpoint_id DESC ${limitSql}`)
      .all(...params) as unknown as CheckpointRow[];

    for (const row of rows) {
      const tuple = await this.rowToTuple(row);
      if (options?.filter) {
        const meta = (tuple.metadata ?? {}) as Record<string, unknown>;
        const matches = Object.entries(options.filter).every(([k, v]) => meta[k] === v);
        if (!matches) continue;
      }
      yield tuple;
    }
  }

  async put(
    config: RunnableConfig,
    checkpoint: Checkpoint,
    metadata: CheckpointMetadata,
    _newVersions: ChannelVersions,
  ): Promise<RunnableConfig> {
    const threadId = config.configurable?.thread_id as string | undefined;
    if (!threadId) {
      throw new Error("Missing configurable.thread_id in RunnableConfig");
    }
    const checkpointNs = (config.configurable?.checkpoint_ns as string | undefined) ?? "";
    const parentId = (config.configurable?.checkpoint_id as string | undefined) ?? null;

    const [cpType, cpBytes] = await this.serde.dumpsTyped(checkpoint);
    const [metaType, metaBytes] = await this.serde.dumpsTyped(metadata);

    this.db
      .prepare(
        `INSERT OR REPLACE INTO checkpoints
          (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, type, checkpoint, metadata_type, metadata)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(
        threadId,
        checkpointNs,
        checkpoint.id,
        parentId,
        cpType,
        cpBytes,
        metaType,
        metaBytes,
      );

    return {
      configurable: {
        thread_id: threadId,
        checkpoint_ns: checkpointNs,
        checkpoint_id: checkpoint.id,
      },
    };
  }

  async putWrites(
    config: RunnableConfig,
    writes: PendingWrite[],
    taskId: string,
    taskPath = "",
  ): Promise<void> {
    const threadId = config.configurable?.thread_id as string | undefined;
    const checkpointId = config.configurable?.checkpoint_id as string | undefined;
    if (!threadId || !checkpointId) {
      throw new Error("Missing thread_id or checkpoint_id in putWrites");
    }
    const checkpointNs = (config.configurable?.checkpoint_ns as string | undefined) ?? "";
    const replaceStmt = this.db.prepare(
      `INSERT OR REPLACE INTO checkpoint_writes
        (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, value, task_path)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
    );
    const ignoreStmt = this.db.prepare(
      `INSERT OR IGNORE INTO checkpoint_writes
        (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, value, task_path)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
    );

    for (let idx = 0; idx < writes.length; idx++) {
      const write = writes[idx];
      if (!write) continue;
      const [channel, value] = write;
      const mappedIdx = WRITES_IDX_MAP[channel] ?? idx;
      const [valType, valBytes] = await this.serde.dumpsTyped(value);
      const stmt = mappedIdx < 0 ? replaceStmt : ignoreStmt;
      stmt.run(
        threadId,
        checkpointNs,
        checkpointId,
        taskId,
        mappedIdx,
        channel,
        valType,
        valBytes,
        taskPath,
      );
    }
  }

  async deleteThread(threadId: string): Promise<void> {
    this.db.prepare("DELETE FROM checkpoints WHERE thread_id = ?").run(threadId);
    this.db.prepare("DELETE FROM checkpoint_writes WHERE thread_id = ?").run(threadId);
  }

  // -- 运维与测试自省方法 --
  countCheckpoints(threadId: string): number {
    const row = this.db
      .prepare("SELECT COUNT(*) as cnt FROM checkpoints WHERE thread_id = ?")
      .get(threadId) as { cnt: number };
    return row.cnt;
  }

  listThreads(): string[] {
    const rows = this.db
      .prepare("SELECT DISTINCT thread_id FROM checkpoints ORDER BY thread_id ASC")
      .all() as { thread_id: string }[];
    return rows.map((r) => r.thread_id);
  }

  close(): void {
    if (!this.closed) {
      this.closed = true;
      this.db.close();
    }
  }
}
