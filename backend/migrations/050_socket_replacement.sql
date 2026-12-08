-- 冬场插口换修：实物插口身份独立于调音通道名。
-- 通道 code（如 CH-01）保持不变，mixer_inputs.socket_ref 指向当前在位的实物插口；
-- 历史联测/复声量读通过 handover_observations.socket_ref 永久归属到测量时的插口。

CREATE TABLE physical_sockets (
    socket_ref text PRIMARY KEY,
    broadcast_code text NOT NULL REFERENCES broadcasts(code),
    rated_gain_db float NOT NULL CHECK (rated_gain_db BETWEEN 0 AND 20),
    rated_delay_ms float NOT NULL CHECK (rated_delay_ms BETWEEN 5 AND 2000),
    state text NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'replaced', 'retired')),
    replaced_by text REFERENCES physical_sockets(socket_ref),
    note text,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 既有 mixer_inputs.socket_ref 就是已登记的实物插口（含各自独立配额）。
INSERT INTO physical_sockets(socket_ref, broadcast_code, rated_gain_db, rated_delay_ms, state)
SELECT DISTINCT socket_ref, broadcast_code, max_gain_db, max_delay_ms, 'active'
FROM mixer_inputs
ON CONFLICT (socket_ref) DO NOTHING;

-- 更换单：order_code 是重试幂等键；同一单号重复提交只返回原单，不重复落库。
CREATE TABLE socket_replacements (
    order_code text PRIMARY KEY,
    broadcast_code text NOT NULL REFERENCES broadcasts(code),
    channel_code text NOT NULL,
    old_socket_ref text NOT NULL REFERENCES physical_sockets(socket_ref),
    new_socket_ref text NOT NULL REFERENCES physical_sockets(socket_ref),
    old_max_gain_db float NOT NULL CHECK (old_max_gain_db BETWEEN 0 AND 20),
    old_max_delay_ms float NOT NULL CHECK (old_max_delay_ms BETWEEN 5 AND 2000),
    new_max_gain_db float NOT NULL CHECK (new_max_gain_db BETWEEN 0 AND 20),
    new_max_delay_ms float NOT NULL CHECK (new_max_delay_ms BETWEEN 5 AND 2000),
    reason text,
    status text NOT NULL DEFAULT 'applied' CHECK (status IN ('registered', 'applied', 'voided')),
    created_by text NOT NULL REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    applied_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT socket_replacement_channel_fk
        FOREIGN KEY (broadcast_code, channel_code) REFERENCES mixer_inputs(broadcast_code, code),
    CONSTRAINT socket_replacement_distinct CHECK (old_socket_ref <> new_socket_ref)
);
CREATE INDEX socket_replacements_channel_idx
    ON socket_replacements(broadcast_code, channel_code, applied_at);

-- 联测记录补齐插口归属与记录到达时间：晚到的旧插口记录仍可留痕，但不能冒充新插口证据。
ALTER TABLE handover_observations
    ADD COLUMN IF NOT EXISTS socket_ref text REFERENCES physical_sockets(socket_ref);
ALTER TABLE handover_observations
    ADD COLUMN IF NOT EXISTS recorded_at timestamptz NOT NULL DEFAULT now();

-- 迁移时点的历史观测全部属于通道当时绑定的旧插口（换修单尚未产生）。
UPDATE handover_observations o
SET socket_ref = m.socket_ref
FROM handovers h
JOIN input_allocations a ON a.code = h.to_code
JOIN mixer_inputs m ON m.broadcast_code = a.broadcast_code AND m.code = a.channel_code
WHERE o.handover_code = h.code AND o.socket_ref IS NULL;

-- 导播在原交接记录上作出的分类结论（不新建交接；同一更换单+交接唯一）。
CREATE TABLE socket_replacement_reviews (
    replacement_code text NOT NULL REFERENCES socket_replacements(order_code),
    handover_code text NOT NULL REFERENCES handovers(code),
    decision text NOT NULL CHECK (decision IN
        ('continue_original_advice', 'await_new_socket_retest',
         'new_socket_verified', 'preserved_receipt')),
    note text,
    reviewed_by text NOT NULL REFERENCES users(username),
    reviewed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (replacement_code, handover_code)
);
