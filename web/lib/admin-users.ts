export const roleLabels = {
  admin: "系统管理员",
  device: "设备管理员",
  dispatcher: "值班人员",
  technician: "维修工程师",
  reviewer: "复检人员",
  viewer: "管理人员（只读）",
} as const;

export type AdminRole = keyof typeof roleLabels;
export const roles = Object.keys(roleLabels) as AdminRole[];

export const roleDescriptions: Record<AdminRole, string> = {
  admin: "管理站点配置、账号和人员权限",
  device: "登记设备，维护设备资料和采集配置",
  dispatcher: "监控运行状态，确认告警并分派工单",
  technician: "处理维修任务，记录维修结果与换件信息",
  reviewer: "复核维修结果，验收或退回工单",
  viewer: "查看运行报表和统计信息",
};

export type Account = {
  username: string;
  role: AdminRole;
  enabled: boolean;
  revision: number;
  created_at: number;
  last_login_at: number | null;
  active_sessions: number;
};

export type AccountDirectory = {
  actor: string;
  users: Account[];
  audit: { id: number; at: number; action: string; target: string; actor: string; detail: string }[];
};

export const auditLabels: Record<string, string> = {
  initialize: "初始化管理员",
  create: "新建账号",
  login: "登录成功",
  login_failed: "登录失败",
  logout: "退出登录",
  reset_password: "重置密码",
  role: "调整角色",
  enable: "启用账号",
  disable: "停用账号",
  revoke: "撤销会话",
};

const messages: Record<string, string> = {
  session_required: "登录已失效，请重新登录。",
  invalid_credentials: "账号或密码不正确，请重新输入。",
  site_unavailable: "本站账号服务暂不可用，请联系系统管理员检查配置。",
  rate_limited: "尝试次数过多，请稍后再试。",
  admin_required: "只有系统管理员可以管理本站账号。",
  invalid_username: "登录名格式有误，请检查字符和长度。",
  invalid_password: "请输入 12 至 128 个字符的密码，不能全为空白。",
  invalid_role: "请选择有效角色。",
  invalid_input: "请检查表单内容后重试。",
  username_exists: "登录名已被使用，请换一个。",
  last_admin: "请先启用另一位系统管理员，再调整此账号。",
  version_conflict: "此账号已被更新，请取消编辑并刷新列表。",
  user_not_found: "找不到此账号，请刷新列表。",
};

export function accountMessage(error: unknown, login = false) {
  const { reason, status } = (error ?? {}) as { reason?: string; status?: number };
  if (status === 401) return login ? messages.invalid_credentials! : messages.session_required!;
  if (status === 429) return messages.rate_limited!;
  if (status === 403) return login ? "本站暂不允许登录，请联系管理员。" : messages.admin_required!;
  if (login && status === 422) return messages.invalid_credentials!;
  if (reason && Object.prototype.hasOwnProperty.call(messages, reason)) return messages[reason]!;
  return login ? "暂时无法登录，请检查站点连接后重试。" : "操作未完成，请刷新列表并确认账号状态。";
}

/** Accept only a path on this site, including a possible page query and fragment. */
export function loginDestination(next: string | null) {
  const fallback = "/";
  if (!next || !next.startsWith("/") || /[\\\x00-\x1f\x7f]/.test(next)) return fallback;
  const origin = "https://console.invalid";
  try {
    const url = new URL(next, origin);
    if (
      url.origin !== origin ||
      next.startsWith("//") ||
      url.pathname.startsWith("//") ||
      /%(?:2f|5c|25)/i.test(url.pathname) ||
      /^\/(?:api|login|_next)(?:\/|$)/i.test(url.pathname)
    ) return fallback;
    return url.pathname + url.search + url.hash;
  } catch {
    return fallback;
  }
}

export const accountField = "dd-field w-full rounded-[var(--radius-token)] border text-sm";
