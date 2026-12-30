export interface paths {
    "/api/v1/health": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Health */
        get: operations["health_api_v1_health_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/status": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Status
         * @description 服务活着没。读 `service_ctl` 的 status.json（和命令行同一份事实）。
         */
        get: operations["status_api_v1_status_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/handlers": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Handlers
         * @description 页面允许做的写操作（**不要在前端硬编码**，每次从这读）。
         */
        get: operations["handlers_api_v1_handlers_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/users": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Users */
        get: operations["users_api_v1_users_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/muted": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Muted */
        get: operations["muted_api_v1_muted_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/rules": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Rules
         * @description **这个用户**已生效的常驻规则（合并 global → user → thread）。
         *
         *     弹层用：`scope=all|global|user` 过滤、`q` 搜 key/value、游标翻页。
         */
        get: operations["rules_api_v1_rules_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/prompts/overview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Prompts Overview
         * @description 提示词主页：**每个用户一行数字**（规则数、画像数、人格、补充要求）。
         *
         *     只读汇总，不读规则正文 —— 主页要能"一眼看完有几个人、各多少条"。
         */
        get: operations["prompts_overview_api_v1_prompts_overview_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/prompt-presets": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Prompt Presets
         * @description 一键添加的建议库（点一下只填文字，不直接写库）。
         */
        get: operations["prompt_presets_api_v1_prompt_presets_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/personas": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Personas
         * @description 可用人格（给提示词页的"默认人格"选择用）。
         */
        get: operations["personas_api_v1_personas_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/tenants": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Tenants
         * @description 有哪些会话库（每个 chat 一个库），各自多少条对话/最新时间。
         *
         *     控制台默认 `tenant=all` 就是这个列表的来源 —— 早先只查 `default`，
         *     所以朋友那边的对话一条都看不到。
         */
        get: operations["tenants_api_v1_tenants_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/traces": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Traces
         * @description 逐轮追踪列表。`tenant=all`（默认）会跨所有会话库合并。
         *
         *     为什么要 `all`：控制台原来只查 `default`，而每个 chat 是独立库 ——
         *     别人聊得再多，页面也是空的。
         */
        get: operations["traces_api_v1_traces_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/traces/{trace_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Trace Detail
         * @description 单轮详情。
         *
         *     `include` 留空 = 只返回汇总 + `blob_meta`（**不返回大块正文**）。
         *     要正文就 `?include=prompt,retrieval`（或 `all`），或者单独取
         *     `/traces/{trace_id}/blobs/{name}`。
         *
         *     为什么要这样：prompt 可能是几 MB，详情页一打开就全拉会卡死；
         *     而页面 90% 的时间只想看"这轮发生了什么"。
         */
        get: operations["trace_detail_api_v1_traces__trace_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/traces/{trace_id}/blobs/{name}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Trace Blob
         * @description 单独取一个大块（展开时才请求，避免一次拉几 MB）。
         */
        get: operations["trace_blob_api_v1_traces__trace_id__blobs__name__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/profiles/{user}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Profile
         * @description 这个人的画像（**合并后的有效值**）+ 下一轮真正会被注入的那段文本。
         *
         *     `items` 里每条都带 `scope`：看到 `scope=global` 就知道它是继承来的。
         *     页面要显示"这句话从哪继承的"，靠的就是这个字段。
         */
        get: operations["profile_api_v1_profiles__user__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/ops": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** List Ops */
        get: operations["list_ops_api_v1_ops_get"];
        put?: never;
        /**
         * Submit Op
         * @description 提交写操作。
         *
         *     - `dry_run=true` → 返回 `waiting_confirmation`（**没有副作用**）；
         *     - 带 `idempotency_key` 时重复提交返回同一条记录；
         *     - 危险/长任务/写锁范围见 `GET /api/v1/handlers`。
         */
        post: operations["submit_op_api_v1_ops_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/ops/{operation_id}/confirm": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Confirm Op
         * @description 确认一次 dry-run 的结果，执行**同一条**操作。
         *
         *     必须带 dry-run 返回的 `preview_hash`：
         *     参数或目标状态在预检之后变了，会被拒绝（409），需要重新 dry-run。
         */
        post: operations["confirm_op_api_v1_ops__operation_id__confirm_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/ops/{operation_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Show Op */
        get: operations["show_op_api_v1_ops__operation_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/agents": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Agents
         * @description 子智能体列表（含每个的最近一次运行）。默认全部停用。
         */
        get: operations["agents_api_v1_agents_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/proactive": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Proactive
         * @description 主动消息：配置（带继承来源）+ 各会话状态 + 最近事件。
         *
         *     **默认关闭**：`enabled=false` 时不会排期、也不会发送。
         */
        get: operations["proactive_api_v1_proactive_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/prompt-candidates": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Prompt Candidates
         * @description 提示词候选（默认只看待审）。**候选本身不改任何东西。**
         */
        get: operations["prompt_candidates_api_v1_prompt_candidates_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/agents/{name}/runs": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Agent Runs
         * @description 某个子智能体的运行记录（最新的在前）。
         */
        get: operations["agent_runs_api_v1_agents__name__runs_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/agents/runs/{run_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Agent Run Detail
         * @description 一次运行的完整输出（报告/候选）。
         */
        get: operations["agent_run_detail_api_v1_agents_runs__run_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/tools": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Tools
         * @description 内置工具的**默认列表** + 这个用户当前生效状态 + 覆盖记录 + MCP 登记。
         *
         *     `scope` 告诉你这条是被哪一层决定的：空 = 内置默认，`user`/`thread` = 被覆盖。
         */
        get: operations["tools_api_v1_tools_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/logs": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Logs
         * @description 某个来源的最后 N 行日志（`service` / `console` / `api`）。
         *
         *     `q` 做关键词过滤；返回的每行带 `line_no`，点开详情时用它取上下文。
         */
        get: operations["logs_api_v1_logs_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/logs/context": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Logs Context
         * @description 取某一行前后 N 行（页面点一行看"具体状况"）。
         */
        get: operations["logs_context_api_v1_logs_context_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/keys": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Keys
         * @description 已登记的 LLM Key（只返回掩码）。切换/删除走 `/ops`。
         */
        get: operations["list_keys_api_v1_keys_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/keys/current": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Current Key View
         * @description 当前实际生效的 Key（掩码 + 来源）。
         */
        get: operations["current_key_view_api_v1_keys_current_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
}
export type webhooks = Record<string, never>;
export interface components {
    schemas: {
        /**
         * AgentRow
         * @description 一个子智能体（后台任务执行者）。默认停用。
         */
        AgentRow: {
            /** Name */
            name: string;
            /**
             * Label
             * @default
             */
            label: string;
            /**
             * Kind
             * @description scan（确定性扫描）/ llm（有界循环）
             * @default scan
             */
            kind: string;
            /**
             * Enabled
             * @default false
             */
            enabled: boolean;
            /**
             * Trigger
             * @default manual
             */
            trigger: string;
            /**
             * Max Rounds
             * @default 3
             */
            max_rounds: number;
            /**
             * Max Calls
             * @default 5
             */
            max_calls: number;
            /**
             * Timeout S
             * @default 120
             */
            timeout_s: number;
            /** Tools */
            tools?: string[];
            /**
             * Updated At
             * @default
             */
            updated_at: string;
            last_run?: components["schemas"]["AgentRun"] | null;
        };
        /** AgentRun */
        AgentRun: {
            /** Run Id */
            run_id: string;
            /** Agent */
            agent: string;
            /**
             * Status
             * @description ok/failed/skipped/budget_exceeded/running
             */
            status: string;
            /**
             * Trigger
             * @default manual
             */
            trigger: string;
            /**
             * Tenant
             * @default
             */
            tenant: string;
            /**
             * Tokens
             * @default 0
             */
            tokens: number;
            /**
             * Cost Note
             * @default
             */
            cost_note: string;
            /**
             * Error
             * @default
             */
            error: string;
            /**
             * Created At
             * @default
             */
            created_at: string;
            /** Finished At */
            finished_at?: string | null;
            /** Output */
            output?: {
                [key: string]: unknown;
            };
        };
        /** HTTPValidationError */
        HTTPValidationError: {
            /** Detail */
            detail?: components["schemas"]["ValidationError"][];
        };
        /** HandlerInfo */
        HandlerInfo: {
            /** Type */
            type: string;
            /** Label */
            label: string;
            /** Requires */
            requires: string[];
            /** Danger */
            danger: boolean;
            /** Long */
            long: boolean;
            /** Lock Scope */
            lock_scope: string;
            /**
             * Notes
             * @default
             */
            notes: string;
        };
        /** Health */
        Health: {
            /** Ok */
            ok: boolean;
            /** Version */
            version: string;
            /** Time */
            time: string;
        };
        /** KeyCurrent */
        KeyCurrent: {
            /** Masked */
            masked: string;
            /** Label */
            label: string;
            /**
             * Source
             * @description key_store / env / none
             */
            source: string;
        };
        /**
         * KeyRow
         * @description LLM API Key 登记行。API 只返回掩码，不回显明文。
         */
        KeyRow: {
            /** Key Id */
            key_id: string;
            /** Label */
            label: string;
            /**
             * Provider
             * @default deepseek
             */
            provider: string;
            /**
             * Base Url
             * @default
             */
            base_url: string;
            /** Masked */
            masked: string;
            /**
             * Active
             * @default false
             */
            active: boolean;
            /**
             * Note
             * @default
             */
            note: string;
            /**
             * Created At
             * @default
             */
            created_at: string;
            /**
             * Updated At
             * @default
             */
            updated_at: string;
        };
        /** LogLine */
        LogLine: {
            /** Line No */
            line_no: number;
            /**
             * Time
             * @default
             */
            time: string;
            /**
             * Level
             * @default info
             */
            level: string;
            /** Text */
            text: string;
            /**
             * Focus
             * @default false
             */
            focus: boolean;
        };
        /** LogSource */
        LogSource: {
            /** Source */
            source: string;
            /** Label */
            label: string;
            /**
             * Note
             * @default
             */
            note: string;
            /**
             * Available
             * @default false
             */
            available: boolean;
            /**
             * File
             * @default
             */
            file: string;
            /**
             * Size
             * @default 0
             */
            size: number;
        };
        /** LogView */
        LogView: {
            /** Source */
            source: string;
            /**
             * File
             * @default
             */
            file: string;
            /**
             * Total
             * @default 0
             */
            total: number;
            /**
             * Available
             * @default true
             */
            available: boolean;
            /** Items */
            items?: components["schemas"]["LogLine"][];
            /** Sources */
            sources?: components["schemas"]["LogSource"][];
        };
        /** McpServer */
        McpServer: {
            /** Name */
            name: string;
            /**
             * Label
             * @default
             */
            label: string;
            /**
             * Transport
             * @default stdio
             */
            transport: string;
            /**
             * Command
             * @default
             */
            command: string;
            /** Args */
            args?: string[];
            /**
             * Url
             * @default
             */
            url: string;
            /**
             * Enabled
             * @default false
             */
            enabled: boolean;
            /**
             * Note
             * @default
             */
            note: string;
            /**
             * Created At
             * @default
             */
            created_at: string;
            /**
             * Updated At
             * @default
             */
            updated_at: string;
        };
        /** MuteEntry */
        MuteEntry: {
            /** Chat Id */
            chat_id: string;
            /**
             * Reason
             * @default
             */
            reason: string;
            /** Until */
            until?: string | null;
            /**
             * At
             * @default
             */
            at: string;
        };
        /**
         * OpConfirm
         * @description 确认一次 dry-run 的结果（必须带原预检的指纹）。
         */
        OpConfirm: {
            /**
             * Preview Hash
             * @description dry-run 返回的 preview_hash，原样回传
             */
            preview_hash: string;
        };
        /**
         * OpSubmit
         * @description 提交一个写操作。**危险操作请先 `dry_run=true`**。
         */
        OpSubmit: {
            /**
             * Type
             * @description 必须是 GET /api/v1/handlers 里列出的 type
             */
            type: string;
            /** Payload */
            payload?: {
                [key: string]: unknown;
            };
            /**
             * Target
             * @default
             */
            target: string;
            /**
             * Reason
             * @default
             */
            reason: string;
            /**
             * Dry Run
             * @default false
             */
            dry_run: boolean;
            /**
             * Idempotency Key
             * @description 幂等键：同键同内容返回原操作；同键不同内容返回 409
             */
            idempotency_key?: string | null;
            /**
             * Confirm Of
             * @description 要确认的 dry-run 操作号（带它时不再新建操作，直接执行那一条）
             */
            confirm_of?: string | null;
            /**
             * Preview Hash
             * @description dry-run 返回的 preview_hash；和 confirm_of 一起用
             */
            preview_hash?: string | null;
        };
        /** Operation */
        Operation: {
            /** Operation Id */
            operation_id: string;
            /** Op Type */
            op_type: string;
            /**
             * Target
             * @default
             */
            target: string;
            /**
             * Requested By
             * @default
             */
            requested_by: string;
            /**
             * Reason
             * @default
             */
            reason: string;
            /** Status */
            status: string;
            /**
             * Stage
             * @default
             */
            stage: string;
            /**
             * Error
             * @default
             */
            error: string;
            /**
             * Dry Run
             * @default false
             */
            dry_run: boolean;
            /**
             * Preview Hash
             * @default
             */
            preview_hash: string;
            /** Expires At */
            expires_at?: string | null;
            /** Confirmed At */
            confirmed_at?: string | null;
            /** Created At */
            created_at: string;
            /** Started At */
            started_at?: string | null;
            /** Finished At */
            finished_at?: string | null;
            /** Payload */
            payload?: {
                [key: string]: unknown;
            } | null;
            /** Before */
            before?: unknown;
            /** After */
            after?: unknown;
            /** Result */
            result?: unknown;
        };
        /** Page[MuteEntry] */
        Page_MuteEntry_: {
            /** Items */
            items: components["schemas"]["MuteEntry"][];
            /** Next Cursor */
            next_cursor?: string | null;
        };
        /** Page[Operation] */
        Page_Operation_: {
            /** Items */
            items: components["schemas"]["Operation"][];
            /** Next Cursor */
            next_cursor?: string | null;
        };
        /** Page[TraceSummary] */
        Page_TraceSummary_: {
            /** Items */
            items: components["schemas"]["TraceSummary"][];
            /** Next Cursor */
            next_cursor?: string | null;
        };
        /** Page[UserRow] */
        Page_UserRow_: {
            /** Items */
            items: components["schemas"]["UserRow"][];
            /** Next Cursor */
            next_cursor?: string | null;
        };
        /** PersonaItem */
        PersonaItem: {
            /** Name */
            name: string;
            /**
             * Title
             * @default
             */
            title: string;
            /**
             * Summary
             * @default
             */
            summary: string;
        };
        /** PresetItem */
        PresetItem: {
            /** Id */
            id: string;
            /** Category */
            category: string;
            /**
             * Category Label
             * @default
             */
            category_label: string;
            /** Label */
            label: string;
            /** Value */
            value: string;
            /**
             * Note
             * @default
             */
            note: string;
        };
        /**
         * ProactiveConfigItem
         * @description 一个主动消息配置项（带继承来源）。
         */
        ProactiveConfigItem: {
            /** Key */
            key: string;
            /** Value */
            value: string;
            /**
             * Source
             * @description default / global / user
             */
            source: string;
            /**
             * Scope
             * @default default
             */
            scope: string;
        };
        /** ProactiveEvent */
        ProactiveEvent: {
            /** Event Id */
            event_id: string;
            /** Chat Id */
            chat_id: string;
            /** Kind */
            kind: string;
            /** Detail */
            detail?: {
                [key: string]: unknown;
            };
            /**
             * Created At
             * @default
             */
            created_at: string;
        };
        /**
         * ProactiveState
         * @description 一个会话的主动消息状态。
         */
        ProactiveState: {
            /** Chat Id */
            chat_id: string;
            /**
             * Owner Id
             * @default
             */
            owner_id: string;
            /**
             * Base At
             * @default
             */
            base_at: string;
            /**
             * Target At
             * @default
             */
            target_at: string;
            /**
             * Next Due At
             * @default
             */
            next_due_at: string;
            /**
             * Last User At
             * @default
             */
            last_user_at: string;
            /**
             * Last Send At
             * @default
             */
            last_send_at: string;
            /**
             * Unanswered
             * @default 0
             */
            unanswered: number;
            /**
             * Today Count
             * @default 0
             */
            today_count: number;
            /**
             * Busy
             * @default false
             */
            busy: boolean;
            /**
             * Busy Until
             * @default
             */
            busy_until: string;
            /**
             * Paused Until
             * @default
             */
            paused_until: string;
            /**
             * Note
             * @default
             */
            note: string;
            /**
             * Updated At
             * @default
             */
            updated_at: string;
        };
        /** ProactiveView */
        ProactiveView: {
            /**
             * Enabled
             * @default false
             */
            enabled: boolean;
            /** Config */
            config?: components["schemas"]["ProactiveConfigItem"][];
            /** States */
            states?: components["schemas"]["ProactiveState"][];
            /** Events */
            events?: components["schemas"]["ProactiveEvent"][];
        };
        /**
         * ProfileRow
         * @description 一条画像（合并后的有效值，带它来自哪一层）。
         */
        ProfileRow: {
            /**
             * Scope
             * @description global / user / thread —— 这层赢了，所以页面能显示继承来源
             */
            scope: string;
            /**
             * Owner
             * @default
             */
            owner: string;
            /**
             * Section
             * @description identity / preference / context
             */
            section: string;
            /** Key */
            key: string;
            /** Value */
            value: string;
            /**
             * Source
             * @description human / auto
             * @default human
             */
            source: string;
            /**
             * Locked
             * @default false
             */
            locked: boolean;
            /**
             * Confidence
             * @default 1
             */
            confidence: number;
            /**
             * Source Refs
             * @default
             */
            source_refs: string;
            /**
             * Updated At
             * @default
             */
            updated_at: string;
        };
        /** ProfileView */
        ProfileView: {
            /**
             * User
             * @description U003 或完整 chat_id
             */
            user: string;
            /**
             * Owner
             * @description 内部用的 owner（U003）
             */
            owner: string;
            /**
             * Thread Id
             * @default
             */
            thread_id: string;
            /** Items */
            items?: components["schemas"]["ProfileRow"][];
            /**
             * Rendered
             * @description 下一轮会注入的画像块原文
             * @default
             */
            rendered: string;
            /**
             * Rendered Chars
             * @default 0
             */
            rendered_chars: number;
            /**
             * Max Chars
             * @default 400
             */
            max_chars: number;
        };
        /**
         * PromptCandidate
         * @description 一条提示词候选：子智能体写、人审后才生效。
         */
        PromptCandidate: {
            /** Candidate Id */
            candidate_id: string;
            /**
             * Kind
             * @description rule_new / rule_update
             */
            kind: string;
            /** Target */
            target: string;
            /**
             * Before Text
             * @default
             */
            before_text: string;
            /** After Text */
            after_text: string;
            /**
             * Reason
             * @default
             */
            reason: string;
            /**
             * Evidence
             * @description 证据 trace_id
             */
            evidence?: string[];
            /**
             * Confidence
             * @default 0.5
             */
            confidence: number;
            /**
             * Status
             * @description pending/accepted/rejected
             * @default pending
             */
            status: string;
            /**
             * Run Id
             * @default
             */
            run_id: string;
            /**
             * Reviewed By
             * @default
             */
            reviewed_by: string;
            /**
             * Review Note
             * @default
             */
            review_note: string;
            /** Reviewed At */
            reviewed_at?: string | null;
            /**
             * Created At
             * @default
             */
            created_at: string;
        };
        /** PromptOverview */
        PromptOverview: {
            /** Users */
            users?: components["schemas"]["PromptUserCard"][];
            /**
             * Default Persona
             * @default
             */
            default_persona: string;
            /**
             * Total Rules
             * @default 0
             */
            total_rules: number;
        };
        /**
         * PromptUserCard
         * @description 提示词主页的一张卡片：**只有数字**，规则内容在弹层里看。
         */
        PromptUserCard: {
            /** User No */
            user_no: number;
            /** Owner */
            owner: string;
            /**
             * Chat Id
             * @default
             */
            chat_id: string;
            /**
             * Tenant
             * @default
             */
            tenant: string;
            /**
             * Alias
             * @default
             */
            alias: string;
            /**
             * Label
             * @default
             */
            label: string;
            /**
             * Persona
             * @default
             */
            persona: string;
            /**
             * Persona Overridden
             * @default false
             */
            persona_overridden: boolean;
            /**
             * Rule Total
             * @default 0
             */
            rule_total: number;
            /**
             * Rule Default
             * @default 0
             */
            rule_default: number;
            /**
             * Rule User
             * @default 0
             */
            rule_user: number;
            /**
             * Profile Count
             * @default 0
             */
            profile_count: number;
            /**
             * Extra Prompt Len
             * @default 0
             */
            extra_prompt_len: number;
            /**
             * Updated At
             * @default
             */
            updated_at: string;
        };
        /** RuleItem */
        RuleItem: {
            /** Key */
            key: string;
            /** Value */
            value: string;
            /**
             * Scope
             * @description global（默认）/ user（这个用户）/ thread（这条线）
             */
            scope: string;
            /**
             * Owner Id
             * @default
             */
            owner_id: string;
            /**
             * Status
             * @default active
             */
            status: string;
            /**
             * Priority
             * @default 50
             */
            priority: number;
            /**
             * Origin
             * @description base（内置）/ user（人工）/ auto（对话抽出）
             * @default
             */
            origin: string;
            /**
             * Updated At
             * @default
             */
            updated_at: string;
        };
        /** RulePage */
        RulePage: {
            /**
             * User
             * @default
             */
            user: string;
            /**
             * Owner
             * @default
             */
            owner: string;
            /** Items */
            items?: components["schemas"]["RuleItem"][];
            /** Next Cursor */
            next_cursor?: string | null;
            /** Counts */
            counts?: {
                [key: string]: number;
            };
        };
        /** ServiceStatus */
        ServiceStatus: {
            /** Ok */
            ok: boolean;
            /** Alive */
            alive: boolean;
            /** Directory */
            directory?: string | null;
            /** State */
            state?: string | null;
            /** Pid */
            pid?: number | null;
            /** Persona */
            persona?: string | null;
            /** Started At */
            started_at?: string | null;
            /** Updated At */
            updated_at?: string | null;
            /** Stats */
            stats?: {
                [key: string]: unknown;
            } | null;
        };
        /**
         * TenantInfo
         * @description 一个会话库（一个 chat = 一个租户）。
         */
        TenantInfo: {
            /** Name */
            name: string;
            /**
             * Db
             * @default
             */
            db: string;
            /**
             * Trace Count
             * @default 0
             */
            trace_count: number;
            /**
             * Last Trace At
             * @default
             */
            last_trace_at: string;
        };
        /** ToolOverride */
        ToolOverride: {
            /** Scope */
            scope: string;
            /**
             * Owner
             * @default
             */
            owner: string;
            /** Tool */
            tool: string;
            /** Enabled */
            enabled: boolean;
            /** Config */
            config?: {
                [key: string]: unknown;
            };
            /**
             * Note
             * @default
             */
            note: string;
            /**
             * Updated At
             * @default
             */
            updated_at: string;
        };
        /**
         * ToolRow
         * @description 一个内置工具（默认列表）在**当前用户**下的生效状态。
         */
        ToolRow: {
            /** Name */
            name: string;
            /** Label */
            label: string;
            /**
             * Description
             * @default
             */
            description: string;
            /**
             * Default Enabled
             * @default false
             */
            default_enabled: boolean;
            /**
             * Enabled
             * @default false
             */
            enabled: boolean;
            /**
             * Scope
             * @description 这一层的覆盖赢了：global/user/thread；空=用内置默认
             * @default
             */
            scope: string;
            /**
             * Owner
             * @default
             */
            owner: string;
            /** Config */
            config?: {
                [key: string]: unknown;
            };
            /**
             * Cost Note
             * @default
             */
            cost_note: string;
        };
        /** ToolsView */
        ToolsView: {
            /**
             * User
             * @default
             */
            user: string;
            /**
             * Owner
             * @default
             */
            owner: string;
            /**
             * Thread Id
             * @default
             */
            thread_id: string;
            /** Items */
            items?: components["schemas"]["ToolRow"][];
            /** Overrides */
            overrides?: components["schemas"]["ToolOverride"][];
            /** Mcp */
            mcp?: components["schemas"]["McpServer"][];
        };
        /** TraceBlob */
        TraceBlob: {
            /** Name */
            name: string;
            /** Value */
            value?: unknown;
        };
        /**
         * TraceBlobs
         * @description 详情页才加载的大块。缺块时给空值，页面要能显示"这一块没采集到"。
         */
        TraceBlobs: {
            /** Prompt */
            prompt?: {
                [key: string]: unknown;
            }[];
            /** Retrieval */
            retrieval?: {
                [key: string]: unknown;
            }[];
            /**
             * Working Set
             * @default
             */
            working_set: string;
            /** Config */
            config?: {
                [key: string]: unknown;
            };
            /** Trim */
            trim?: {
                [key: string]: unknown;
            };
            /** Bubbles */
            bubbles?: string[];
        };
        /**
         * TraceDetail
         * @description 单轮详情。
         *
         *     **默认只返回汇总 + 各块的元信息**（大小/条数），不返回大块正文 ——
         *     prompt 可能几 MB，一次全拉会让详情页卡住。
         *     要正文就带 `?include=prompt,retrieval` 或单独取 `/traces/{id}/blobs/{name}`。
         */
        TraceDetail: {
            /** Trace Id */
            trace_id: string;
            /** Chat Id */
            chat_id: string;
            /**
             * Session Id
             * @default
             */
            session_id: string;
            /**
             * Thread Id
             * @default
             */
            thread_id: string;
            /** Started At */
            started_at: string;
            /** Finished At */
            finished_at?: string | null;
            /** Status */
            status: string;
            /**
             * Stage
             * @default
             */
            stage: string;
            /**
             * Error
             * @default
             */
            error: string;
            /**
             * Input Text
             * @default
             */
            input_text: string;
            /**
             * Reply Text
             * @default
             */
            reply_text: string;
            /**
             * Bubble Count
             * @default 0
             */
            bubble_count: number;
            /** Latency Ms */
            latency_ms?: number | null;
            /**
             * Llm Calls
             * @default 0
             */
            llm_calls: number;
            /**
             * Prompt Tokens
             * @default 0
             */
            prompt_tokens: number;
            /**
             * Completion Tokens
             * @default 0
             */
            completion_tokens: number;
            /**
             * Cache Hit Tokens
             * @default 0
             */
            cache_hit_tokens: number;
            /**
             * Cache Miss Tokens
             * @default 0
             */
            cache_miss_tokens: number;
            /**
             * Confidence
             * @default
             */
            confidence: string;
            /**
             * Source Layer
             * @default
             */
            source_layer: string;
            /**
             * Memory Route
             * @default
             */
            memory_route: string;
            /**
             * Memory Route Reason
             * @default
             */
            memory_route_reason: string;
            /**
             * Route Signal
             * @default
             */
            route_signal: string;
            /**
             * Route Why
             * @default
             */
            route_why: string;
            /**
             * Persona
             * @default
             */
            persona: string;
            /**
             * Extra Prompt
             * @default
             */
            extra_prompt: string;
            /**
             * Git Version
             * @default
             */
            git_version: string;
            /**
             * Tenant
             * @default
             */
            tenant: string;
            blobs?: components["schemas"]["TraceBlobs"] | null;
            /**
             * Blob Meta
             * @description 各块的大小/条数（如 prompt_messages / prompt_chars / retrieval_hits）
             */
            blob_meta?: {
                [key: string]: number;
            };
            /**
             * Included
             * @description 这次实际返回了哪些大块
             */
            included?: string[];
        };
        /**
         * TraceSummary
         * @description 列表页用：**不含大块**（prompt/检索/配置）。
         */
        TraceSummary: {
            /** Trace Id */
            trace_id: string;
            /** Chat Id */
            chat_id: string;
            /**
             * Session Id
             * @default
             */
            session_id: string;
            /**
             * Thread Id
             * @default
             */
            thread_id: string;
            /** Started At */
            started_at: string;
            /** Finished At */
            finished_at?: string | null;
            /** Status */
            status: string;
            /**
             * Stage
             * @default
             */
            stage: string;
            /**
             * Error
             * @default
             */
            error: string;
            /**
             * Input Text
             * @default
             */
            input_text: string;
            /**
             * Reply Text
             * @default
             */
            reply_text: string;
            /**
             * Bubble Count
             * @default 0
             */
            bubble_count: number;
            /** Latency Ms */
            latency_ms?: number | null;
            /**
             * Llm Calls
             * @default 0
             */
            llm_calls: number;
            /**
             * Prompt Tokens
             * @default 0
             */
            prompt_tokens: number;
            /**
             * Completion Tokens
             * @default 0
             */
            completion_tokens: number;
            /**
             * Cache Hit Tokens
             * @default 0
             */
            cache_hit_tokens: number;
            /**
             * Cache Miss Tokens
             * @default 0
             */
            cache_miss_tokens: number;
            /**
             * Confidence
             * @default
             */
            confidence: string;
            /**
             * Source Layer
             * @default
             */
            source_layer: string;
            /**
             * Memory Route
             * @default
             */
            memory_route: string;
            /**
             * Memory Route Reason
             * @default
             */
            memory_route_reason: string;
            /**
             * Route Signal
             * @default
             */
            route_signal: string;
            /**
             * Route Why
             * @default
             */
            route_why: string;
            /**
             * Persona
             * @default
             */
            persona: string;
            /**
             * Extra Prompt
             * @default
             */
            extra_prompt: string;
            /**
             * Git Version
             * @default
             */
            git_version: string;
            /**
             * Tenant
             * @default
             */
            tenant: string;
        };
        /** UserRow */
        UserRow: {
            /** User No */
            user_no: number;
            /** Chat Id */
            chat_id: string;
            /**
             * Alias
             * @default
             */
            alias: string;
            /**
             * Persona
             * @default
             */
            persona: string;
            /**
             * Extra Prompt
             * @default
             */
            extra_prompt: string;
            /**
             * Note
             * @default
             */
            note: string;
            /**
             * Created At
             * @default
             */
            created_at: string;
            /**
             * Updated At
             * @default
             */
            updated_at: string;
            /**
             * Label
             * @default
             */
            label: string;
        };
        /** ValidationError */
        ValidationError: {
            /** Location */
            loc: (string | number)[];
            /** Message */
            msg: string;
            /** Error Type */
            type: string;
            /** Input */
            input?: unknown;
            /** Context */
            ctx?: Record<string, never>;
        };
    };
    responses: never;
    parameters: never;
    requestBodies: never;
    headers: never;
    pathItems: never;
}
export type $defs = Record<string, never>;
export interface operations {
    health_api_v1_health_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Health"];
                };
            };
        };
    };
    status_api_v1_status_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ServiceStatus"];
                };
            };
        };
    };
    handlers_api_v1_handlers_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HandlerInfo"][];
                };
            };
        };
    };
    users_api_v1_users_get: {
        parameters: {
            query?: {
                limit?: number;
                cursor?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Page_UserRow_"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    muted_api_v1_muted_get: {
        parameters: {
            query?: {
                limit?: number;
                cursor?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Page_MuteEntry_"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    rules_api_v1_rules_get: {
        parameters: {
            query?: {
                user?: string;
                tenant?: string;
                scope?: string;
                q?: string;
                limit?: number;
                cursor?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RulePage"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    prompts_overview_api_v1_prompts_overview_get: {
        parameters: {
            query?: {
                tenant?: string;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PromptOverview"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    prompt_presets_api_v1_prompt_presets_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PresetItem"][];
                };
            };
        };
    };
    personas_api_v1_personas_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PersonaItem"][];
                };
            };
        };
    };
    tenants_api_v1_tenants_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TenantInfo"][];
                };
            };
        };
    };
    traces_api_v1_traces_get: {
        parameters: {
            query?: {
                tenant?: string;
                chat_id?: string | null;
                status?: string | null;
                limit?: number;
                cursor?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Page_TraceSummary_"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    trace_detail_api_v1_traces__trace_id__get: {
        parameters: {
            query?: {
                tenant?: string;
                include?: string;
            };
            header?: never;
            path: {
                trace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TraceDetail"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    trace_blob_api_v1_traces__trace_id__blobs__name__get: {
        parameters: {
            query?: {
                tenant?: string;
            };
            header?: never;
            path: {
                trace_id: string;
                name: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TraceBlob"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    profile_api_v1_profiles__user__get: {
        parameters: {
            query?: {
                thread_id?: string;
            };
            header?: never;
            path: {
                user: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProfileView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    list_ops_api_v1_ops_get: {
        parameters: {
            query?: {
                status?: string | null;
                type?: string | null;
                limit?: number;
                cursor?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Page_Operation_"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    submit_op_api_v1_ops_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["OpSubmit"];
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Operation"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    confirm_op_api_v1_ops__operation_id__confirm_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                operation_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["OpConfirm"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Operation"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    show_op_api_v1_ops__operation_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                operation_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Operation"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    agents_api_v1_agents_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AgentRow"][];
                };
            };
        };
    };
    proactive_api_v1_proactive_get: {
        parameters: {
            query?: {
                owner?: string;
                limit?: number;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ProactiveView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    prompt_candidates_api_v1_prompt_candidates_get: {
        parameters: {
            query?: {
                status?: string;
                limit?: number;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PromptCandidate"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    agent_runs_api_v1_agents__name__runs_get: {
        parameters: {
            query?: {
                limit?: number;
            };
            header?: never;
            path: {
                name: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AgentRun"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    agent_run_detail_api_v1_agents_runs__run_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AgentRun"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    tools_api_v1_tools_get: {
        parameters: {
            query?: {
                user?: string;
                thread_id?: string;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ToolsView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    logs_api_v1_logs_get: {
        parameters: {
            query?: {
                source?: string;
                tenant?: string;
                tail?: number;
                q?: string;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LogView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    logs_context_api_v1_logs_context_get: {
        parameters: {
            query?: {
                source?: string;
                line_no?: number;
                tenant?: string;
                radius?: number;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LogView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    list_keys_api_v1_keys_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["KeyRow"][];
                };
            };
        };
    };
    current_key_view_api_v1_keys_current_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["KeyCurrent"];
                };
            };
        };
    };
}
