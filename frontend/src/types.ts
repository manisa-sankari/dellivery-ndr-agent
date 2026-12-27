export type IntakeEvent = {
  tenant_id: string;
  event_id: string;
  awb: string | null;
  ndr_id: string | null;
  reason_code: string | null;
  status: "pending" | "processing" | "processed" | "failed" | "invalid";
  attempts: number;
  conversation_id: string | null;
  last_error: string | null;
  discovered_at: string;
  updated_at: string;
  processed_at: string | null;
};

export type IntakeResponse = {
  checkpoint: {
    status: string;
    last_started_at: string;
    last_completed_at: string | null;
    last_error: string | null;
    events_seen: number;
  } | null;
  events: IntakeEvent[];
};

export type OperationsMetrics = {
  ndr_event_count: number;
  conversation_count: number;
  active_conversation_count: number;
  confirmed_contact_count: number;
  case_counts: Record<OperationsCase["status"], number>;
  average_case_resolution_seconds: number | null;
  delivery_rescue_rate_percent: number | null;
  delivery_rescue_rate_note: string;
};

export type OperationsCase = {
  case_id: string;
  tenant_id: string;
  conversation_id: string;
  cycle_id: number;
  awb: string | null;
  ndr_id: string | null;
  escalation_reason: string;
  priority: string;
  status: "pending" | "assigned" | "in_progress" | "resolved" | "cancelled";
  assigned_operator_id: string | null;
  created_at: string;
  updated_at: string;
  claimed_at: string | null;
  released_at: string | null;
  resolved_at: string | null;
  resolution_outcome: string | null;
};

export type OperationsCasePage = {
  cases: OperationsCase[];
  total: number;
  limit: number;
  offset: number;
};

export type CaseAuditEvent = {
  event_type: string;
  actor_id: string | null;
  details: Record<string, unknown>;
  created_at: string;
};

export type ConversationMessage = {
  role: "agent" | "customer" | "operator" | "system";
  text: string;
  created_at: string;
  delivery_status: "confirmed" | "recorded" | "failed" | "uncertain" | null;
};

export type CaseDetail = {
  case: OperationsCase;
  audit_events: CaseAuditEvent[];
  conversation: {
    conversation_id: string;
    awb: string;
    ndr_id: string | null;
    reason_code: string;
    state: string;
    messages: ConversationMessage[];
  };
};

export type ConversationStatus =
  | "INITIATED"
  | "CONTACTED"
  | "AWAITING_CUSTOMER"
  | "COLLECTING_INFORMATION"
  | "AWAITING_CONFIRMATION"
  | "VALIDATING"
  | "READY_FOR_WRITEBACK"
  | "RESOLVED"
  | "REFUSED"
  | "ESCALATED"
  | "OPTED_OUT"
  | "CLOSED";

export type ConversationSummary = {
  conversation_id: string;
  awb: string;
  ndr_id: string | null;
  status: ConversationStatus;
  reason_code: string;
  created_at: string;
  updated_at: string;
};

export type ConversationListResponse = {
  conversations: ConversationSummary[];
  total: number;
  limit: number;
  offset: number;
};

export type ConversationDetail = ConversationSummary & {
  messages: ConversationMessage[];
  workflow_state: {
    state: ConversationStatus;
    pending_action: string | null;
    escalation_reason: string | null;
    automation_paused: boolean;
    human_owner_id: string | null;
    human_owned_at: string | null;
    resume_state: ConversationStatus | null;
    waiting_generation: number;
    write_actions: Record<string, string>;
    operator_instruction: string | null;
  };
};

export type EvalMessageText = {
  text: string;
};

export type EvalCreateConversationResponse = {
  conversation_id: string;
  messages: EvalMessageText[];
};

export type EvalSendMessageResponse = {
  messages: EvalMessageText[];
};
