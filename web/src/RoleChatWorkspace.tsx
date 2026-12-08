import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  MessageCircle,
  MoreHorizontal,
  Plus,
  RotateCcw,
  Search,
  Trash2,
  Upload,
} from "lucide-react";
import {
  kernelDelete,
  kernelGet,
  kernelPatch,
  kernelPost,
  kernelUpload,
  kernelUrl,
} from "./lib/kernel-api";

type Contact = {
  id: string;
  roleId: string;
  source: "plot" | "material";
  name: string;
  aliases: string[];
  identity?: string;
  background?: string;
  personality?: string;
  speechStyle?: string;
  workTitle?: string;
  ownerWorkId?: string;
  imageUrl: string;
  hasSession: boolean;
  wechatActive?: boolean;
  lastMessage: string;
  updatedAt?: string | null;
};
type Session = {
  id: string;
  userSetting: string;
  history: Array<{
    role: "user" | "assistant";
    content: string;
    status?: string;
    sendSticker?: boolean;
    stickerType?: string | null;
    stickerUrl?: string | null;
    createdAt?: string;
  }>;
  updatedAt?: string;
};
type ContactResponse = { contact: Contact; session: Session };
const RELATION_TAGS = [
  "陌生人",
  "朋友",
  "故人",
  "老师",
  "师徒",
  "恋人",
  "家人",
  "同事",
  "敌人",
];
const CHAT_TIME_SEPARATOR_MS = 5 * 60 * 1000;

function chatTimeLabel(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const time = date.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
  if (date.toDateString() === now.toDateString()) return time;
  return `${date.getMonth() + 1}月${date.getDate()}日 ${time}`;
}

function shouldShowChatTime(
  history: Session["history"],
  index: number,
) {
  const current = history[index]?.createdAt;
  if (!current) return false;
  if (index === 0) return true;
  const previous = history[index - 1]?.createdAt;
  if (!previous) return false;
  const currentTime = Date.parse(current);
  const previousTime = Date.parse(previous);
  return (
    Number.isFinite(currentTime) &&
    Number.isFinite(previousTime) &&
    currentTime - previousTime > CHAT_TIME_SEPARATOR_MS
  );
}

export function RoleChatWorkspace({
  workId,
  onBack,
  initialContactId,
}: {
  workId: string;
  onBack: () => void;
  initialContactId?: string;
}) {
  const [contacts, setContacts] = useState<Contact[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [session, setSession] = useState<Session | null>(null);
  const [query, setQuery] = useState("");
  const [input, setInput] = useState("");
  const [userSetting, setUserSetting] = useState("");
  const [createContact, setCreateContact] = useState<Contact | null>(null);
  const [createPickerOpen, setCreatePickerOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [relationDialog, setRelationDialog] = useState(false);
  const [relationDraft, setRelationDraft] = useState("");
  const [relationDropdownOpen, setRelationDropdownOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const avatarInputRef = useRef<HTMLInputElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);

  const loadContacts = async (preferred = "") => {
    const rows = await kernelGet<Contact[]>(
      `/api/works/${workId}/chat/contacts`,
    );
    setContacts(rows);
    const next =
      preferred ||
      selectedId ||
      rows.find((item) => item.hasSession)?.id ||
      rows[0]?.id ||
      "";
    setSelectedId(next);
    return rows.find((item) => item.id === next) || null;
  };
  useEffect(() => {
    setSession(null);
    void loadContacts(initialContactId || "").catch((reason) =>
      setError(reason instanceof Error ? reason.message : "联系人加载失败"),
    );
  }, [workId, initialContactId]);
  useEffect(() => {
    const timer = window.setInterval(() => {
      void loadContacts(selectedId).catch((reason) =>
        setError(reason instanceof Error ? reason.message : "联系人加载失败"),
      );
      if (selectedId) {
        void kernelGet<ContactResponse>(
          `/api/works/${workId}/chat/contacts/${encodeURIComponent(selectedId)}`,
        ).then((result) => {
          setSession(result.session);
          setUserSetting(result.session.userSetting || "");
        }).catch(() => { /* 会话可能刚被删除或尚未创建 */ });
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [workId, selectedId]);
  const lastMessage = session?.history[session.history.length - 1];
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [session?.history.length, lastMessage?.content, lastMessage?.stickerUrl]);
  const selected = contacts.find((item) => item.id === selectedId) || null;
  const visibleContacts = useMemo(
    () =>
      contacts.filter((item) =>
        item.name
          .toLocaleLowerCase()
          .includes(query.trim().toLocaleLowerCase()),
      ),
    [contacts, query],
  );
  useEffect(() => {
    setRelationDraft(session?.userSetting || "");
  }, [selectedId, session?.id]);
  const openContact = async (contact: Contact) => {
    setSelectedId(contact.id);
    setError("");
    if (!contact.hasSession) {
      setUserSetting("");
      setCreateContact(contact);
      setSession(null);
      return;
    }
    setBusy(true);
    try {
      const result = await kernelGet<ContactResponse>(
        `/api/works/${workId}/chat/contacts/${encodeURIComponent(contact.id)}`,
      );
      setSession(result.session);
      setUserSetting(result.session.userSetting || "");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "会话加载失败");
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    const contact = contacts.find((item) => item.id === selectedId);
    if (contact?.hasSession && !session) void openContact(contact);
  }, [contacts, selectedId, session]);
  const create = async () => {
    if (!createContact) return;
    setBusy(true);
    try {
      const result = await kernelPost<ContactResponse>(
        `/api/works/${workId}/chat/contacts/${encodeURIComponent(createContact.id)}`,
        { user_setting: userSetting },
      );
      setSession(result.session);
      setCreateContact(null);
      setContacts((rows) =>
        rows.map((item) =>
          item.id === createContact.id
            ? { ...item, hasSession: true, updatedAt: result.session.updatedAt }
            : item,
        ),
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "会话创建失败");
    } finally {
      setBusy(false);
    }
  };
  const send = async () => {
    if (!selected || !session || !input.trim() || busy) return;
    const message = input.trim();
    setInput("");
    setBusy(true);
    setSession((current) =>
      current
        ? {
            ...current,
            history: [
              ...current.history,
              { role: "user", content: message },
              { role: "assistant", content: "", status: "generating" },
            ],
          }
        : current,
    );
    try {
      if (userSetting !== session.userSetting)
        await kernelPatch(
          `/api/works/${workId}/chat/contacts/${encodeURIComponent(selected.id)}`,
          { user_setting: userSetting },
        );
      const result = await kernelPost<ContactResponse>(
        `/api/works/${workId}/chat/contacts/${encodeURIComponent(selected.id)}/turn`,
        { message },
      );
      setSession(result.session);
      setContacts((rows) =>
        rows.map((item) =>
          item.id === selected.id
            ? {
                ...item,
                hasSession: true,
                lastMessage: message,
                updatedAt: result.session.updatedAt,
              }
            : item,
        ),
      );
    } catch (reason) {
      setSession((current) =>
        current
          ? { ...current, history: current.history.slice(0, -2) }
          : current,
      );
      setInput(message);
      setError(reason instanceof Error ? reason.message : "发送失败");
    } finally {
      setBusy(false);
    }
  };
  const reset = async () => {
    if (
      !selected ||
      !session ||
      !window.confirm(`确认重置与「${selected.name}」的唯一会话吗？`)
    )
      return;
    setBusy(true);
    try {
      const result = await kernelPost<ContactResponse>(
        `/api/works/${workId}/chat/contacts/${encodeURIComponent(selected.id)}/reset`,
      );
      setSession(result.session);
      setUserSetting(result.session.userSetting || "");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "重置失败");
    } finally {
      setBusy(false);
    }
  };
  const saveRelation = async () => {
    if (!selected || !session) return;
    setBusy(true);
    try {
      const result = await kernelPatch<ContactResponse>(
        `/api/works/${workId}/chat/contacts/${encodeURIComponent(selected.id)}`,
        { user_setting: relationDraft.trim() },
      );
      setSession(result.session);
      setRelationDialog(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "关系标签保存失败");
    } finally {
      setBusy(false);
    }
  };
  const uploadAvatar = async (file: File | null) => {
    if (!file || !selected?.ownerWorkId) return;
    setBusy(true);
    try {
      const form = new FormData();
      form.append("file", file);
      const updated = await kernelUpload<{ imageUrl: string }>(
        `/api/works/${selected.ownerWorkId}/roles/${selected.roleId}/image`,
        form,
      );
      setContacts((rows) =>
        rows.map((item) =>
          item.id === selected.id
            ? { ...item, imageUrl: updated.imageUrl }
            : item,
        ),
      );
      setMenuOpen(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "头像上传失败");
    } finally {
      setBusy(false);
      if (avatarInputRef.current) avatarInputRef.current.value = "";
    }
  };
  const remove = async () => {
    if (
      !selected ||
      !session ||
      !window.confirm(`确认删除与「${selected.name}」的聊天记录吗？`)
    )
      return;
    setBusy(true);
    try {
      await kernelDelete(
        `/api/works/${workId}/chat/contacts/${encodeURIComponent(selected.id)}`,
      );
      setSession(null);
      await loadContacts();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "删除失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid h-[100dvh] overflow-hidden bg-[#e7e8eb] md:grid-cols-[300px_minmax(0,1fr)]">
      <aside className="hidden border-r border-black/5 p-3 md:block">
        <div className="mb-3 flex items-center gap-2">
          <label className="flex min-w-0 flex-1 items-center gap-2 rounded-lg bg-white/80 px-3 py-2 text-sm text-muted-foreground shadow-sm">
            <Search className="size-4" />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="搜索角色"
              className="min-w-0 flex-1 bg-transparent outline-none"
            />
          </label>
          <button
            type="button"
            title="新建会话"
            onClick={() => setCreatePickerOpen(true)}
            className="grid size-9 shrink-0 place-items-center rounded-lg bg-white/80 hover:bg-white"
          >
            <Plus className="size-4" />
          </button>
        </div>
        <div className="space-y-1">
          {visibleContacts.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => void openContact(item)}
              className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left ${item.id === selectedId ? "bg-[#09b96b] text-white" : "hover:bg-white/70"}`}
            >
              {item.imageUrl ? (
                <img
                  src={kernelUrl(item.imageUrl)}
                  alt=""
                  className="size-9 shrink-0 rounded-md object-cover"
                />
              ) : (
                <span className="grid size-9 shrink-0 place-items-center rounded-md bg-brand-soft text-xs font-semibold text-brand">
                  {item.name.slice(0, 1)}
                </span>
              )}
              <span className="min-w-0 flex-1">
                <span className="flex items-center justify-between gap-2">
                  <span className="truncate text-sm font-medium">
                    {item.name}
                  </span>
                  {item.updatedAt && (
                    <span className="text-[10px] opacity-70">
                      {new Date(item.updatedAt).toLocaleDateString()}
                    </span>
                  )}
                </span>
                <span className="mt-0.5 block truncate text-[11px] opacity-70">
                  {item.source === "plot"
                    ? `剧情角色 · ${item.workTitle || "未命名作品"}`
                    : "素材角色"}
                  {item.lastMessage ? ` · ${item.lastMessage}` : ""}
                </span>
              </span>
            </button>
          ))}
        </div>
        {!visibleContacts.length && (
          <p className="px-2 py-8 text-center text-xs text-muted-foreground">
            暂无可聊天角色
          </p>
        )}
      </aside>
      {session?.userSetting && (
        <div className="pointer-events-none fixed right-5 top-16 z-10 rounded-full bg-brand-soft px-3 py-1.5 text-xs text-brand shadow-sm">
          关系：{session.userSetting}
        </div>
      )}
      {selected?.wechatActive && (
        <div className="pointer-events-none fixed right-5 top-[6.5rem] z-10 rounded-full bg-[#e8f7ee] px-3 py-1.5 text-xs text-[#16834b] shadow-sm">
          微信对话中
        </div>
      )}
      <section className="relative flex min-w-0 flex-col overflow-hidden bg-[#f0f2f5]">
        {menuOpen && selected && (
          <aside className="absolute inset-y-0 right-0 z-50 w-80 overflow-y-auto border-l bg-white p-5 shadow-xl">
            <div className="flex items-center justify-between">
              <h2 className="font-semibold">角色信息</h2>
              <button
                type="button"
                onClick={() => setMenuOpen(false)}
                className="text-sm text-muted-foreground"
              >
                关闭
              </button>
            </div>
            <div className="mt-5 flex items-center gap-3">
              <div className="grid size-16 place-items-center overflow-hidden rounded-xl bg-brand-soft text-xl font-semibold text-brand">
                {selected.imageUrl ? (
                  <img
                    src={kernelUrl(selected.imageUrl)}
                    alt=""
                    className="size-full object-cover"
                  />
                ) : (
                  selected.name.slice(0, 1)
                )}
              </div>
              <button
                type="button"
                onClick={() => avatarInputRef.current?.click()}
                className="rounded-lg border px-3 py-2 text-sm"
              >
                上传头像
              </button>
            </div>
            <div className="mt-5 space-y-4 text-sm">
              <p>
                <span className="text-muted-foreground">角色名：</span>
                {selected.name}
              </p>
              <p>
                <span className="text-muted-foreground">来源：</span>
                {selected.source === "plot"
                  ? `${selected.workTitle || "未命名作品"} · 剧情角色`
                  : "角色素材"}
              </p>
              <p>
                <span className="text-muted-foreground">背景：</span>
                {selected.background || "暂无背景信息"}
              </p>
              <p>
                <span className="text-muted-foreground">别名：</span>
                {selected.aliases.length
                  ? selected.aliases.join("、")
                  : "暂无别名"}
              </p>
              <div className="flex items-center gap-2">
                <span className="shrink-0 text-muted-foreground">关系：</span>
                <div className="relative min-w-0 flex-1">
                  <input
                    value={relationDraft}
                    onChange={(event) => setRelationDraft(event.target.value)}
                    onFocus={() => setRelationDropdownOpen(true)}
                    onBlur={() => {
                      window.setTimeout(
                        () => setRelationDropdownOpen(false),
                        120,
                      );
                      if (
                        session &&
                        relationDraft.trim() !== session.userSetting
                      )
                        void saveRelation();
                    }}
                    placeholder="选择或输入关系"
                    className="w-full rounded-lg border bg-surface px-3 py-2 outline-none focus:border-brand"
                  />
                  {relationDropdownOpen && (
                    <div className="absolute inset-x-0 top-full z-10 mt-1 max-h-48 overflow-auto rounded-lg border bg-white p-1 shadow-lg">
                      {RELATION_TAGS.map((tag) => (
                        <button
                          key={tag}
                          type="button"
                          onMouseDown={(event) => event.preventDefault()}
                          onClick={() => {
                            setRelationDraft(tag);
                            setRelationDropdownOpen(false);
                            if (session && tag !== session.userSetting)
                              setTimeout(() => void saveRelation(), 0);
                          }}
                          className="block w-full rounded-md px-3 py-2 text-left text-sm hover:bg-hover"
                        >
                          {tag}
                        </button>
                      ))}
                      <p className="px-3 py-2 text-xs text-muted-foreground">
                        也可以直接输入新标签
                      </p>
                    </div>
                  )}
                </div>
              </div>
            </div>
          </aside>
        )}
        {menuOpen && selected && (
          <aside className="absolute inset-y-0 right-0 z-30 w-80 overflow-y-auto border-l bg-white p-5 shadow-xl">
            <div className="flex items-center justify-between">
              <h2 className="font-semibold">角色信息</h2>
              <button
                type="button"
                onClick={() => setMenuOpen(false)}
                className="text-sm text-muted-foreground"
              >
                关闭
              </button>
            </div>
            <div className="mt-5 flex items-center gap-3">
              <div className="grid size-16 place-items-center overflow-hidden rounded-xl bg-brand-soft text-xl font-semibold text-brand">
                {selected.imageUrl ? (
                  <img
                    src={kernelUrl(selected.imageUrl)}
                    alt=""
                    className="size-full object-cover"
                  />
                ) : (
                  selected.name.slice(0, 1)
                )}
              </div>
              <button
                type="button"
                onClick={() => avatarInputRef.current?.click()}
                className="rounded-lg border px-3 py-2 text-sm"
              >
                上传头像
              </button>
            </div>
            <div className="mt-5 space-y-3 text-sm">
              <p>
                <span className="text-muted-foreground">角色：</span>
                {selected.name}
              </p>
              <p>
                <span className="text-muted-foreground">来源：</span>
                {selected.source === "plot"
                  ? `${selected.workTitle || "未命名作品"} · 剧情角色`
                  : "角色素材"}
              </p>
              {selected.identity && (
                <p>
                  <span className="text-muted-foreground">身份：</span>
                  {selected.identity}
                </p>
              )}
              {selected.background && (
                <p>
                  <span className="text-muted-foreground">背景：</span>
                  {selected.background}
                </p>
              )}
              {selected.personality && (
                <p>
                  <span className="text-muted-foreground">性格：</span>
                  {selected.personality}
                </p>
              )}
              {selected.speechStyle && (
                <p>
                  <span className="text-muted-foreground">口吻：</span>
                  {selected.speechStyle}
                </p>
              )}
            </div>
            <label className="mt-6 block text-sm font-medium">
              关系标签
              <input
                value={relationDraft}
                onChange={(event) => setRelationDraft(event.target.value)}
                onBlur={() => {
                  if (session && relationDraft.trim() !== session.userSetting)
                    void saveRelation();
                }}
                placeholder="点击设置，例如：老师、故人、朋友"
                className="mt-1 w-full rounded-lg border bg-surface px-3 py-2 font-normal outline-none focus:border-brand"
              />
            </label>
            <p className="mt-1 text-xs text-muted-foreground">
              修改后离开输入框会自动保存。
            </p>
          </aside>
        )}
        <header className="relative flex items-center justify-between border-b bg-[#f7f7f7] px-5 py-3">
          <div className="flex min-w-0 items-center gap-3">
            {selected?.imageUrl ? (
              <img
                src={kernelUrl(selected.imageUrl)}
                alt=""
                className="size-10 rounded-md object-cover"
              />
            ) : (
              <span className="grid size-10 shrink-0 place-items-center rounded-md bg-brand-soft text-lg font-semibold text-brand">
                {selected?.name?.slice(0, 1) || "聊"}
              </span>
            )}
            <div className="min-w-0">
              <p className="truncate font-semibold">
                {selected?.name || "角色聊天"}
              </p>
              <p className="truncate text-xs text-muted-foreground">
                {selected
                  ? `${selected.source === "plot" ? `剧情角色 · ${selected.workTitle || "未命名作品"}` : "素材角色"} · 唯一会话`
                  : "选择一个角色开始聊天"}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onBack}
              className="inline-flex items-center gap-1 rounded-lg border bg-white px-3 py-1.5 text-sm"
            >
              <ArrowLeft className="size-4" />
              角色卡
            </button>
            <button
              type="button"
              aria-label="更多角色操作"
              onClick={() => setMenuOpen((value) => !value)}
              className="rounded-lg border bg-white p-2"
            >
              <MoreHorizontal className="size-4" />
            </button>
            {session && (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void reset()}
                  title="重置会话"
                  className="rounded-lg border bg-white p-2 text-destructive disabled:opacity-50"
                >
                  <RotateCcw className="size-4" />
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void remove()}
                  title="删除会话"
                  className="rounded-lg border bg-white p-2 text-destructive disabled:opacity-50"
                >
                  <Trash2 className="size-4" />
                </button>
              </>
            )}
          </div>
          {menuOpen && selected && (
            <div className="absolute right-5 top-14 z-20 w-52 rounded-xl border bg-white p-2 shadow-xl">
              <button
                type="button"
                onClick={() => {
                  setMenuOpen(false);
                  setRelationDraft(session?.userSetting || "");
                  setRelationDialog(true);
                }}
                className="w-full rounded-lg px-3 py-2 text-left text-sm hover:bg-hover"
              >
                查看角色 / 修改关系标签
              </button>
              <button
                type="button"
                onClick={() => avatarInputRef.current?.click()}
                className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm hover:bg-hover"
              >
                <Upload className="size-4" />
                上传头像
              </button>
            </div>
          )}
          <input
            ref={avatarInputRef}
            type="file"
            accept="image/jpeg,image/png,image/webp,image/gif"
            className="hidden"
            onChange={(event) =>
              void uploadAvatar(event.target.files?.[0] || null)
            }
          />
        </header>
        {session ? (
          <>
            <div className="min-h-0 flex-1 space-y-4 overflow-auto bg-[radial-gradient(#d9d9d9_0.7px,transparent_0.7px)] bg-[size:14px_14px] px-5 py-5">
              {session.history.map((item, index) => (
                <div key={`${index}-${item.role}`}>
                  {shouldShowChatTime(session.history, index) && (
                    <div className="mb-3 text-center text-[11px] text-[#9b9b9b]">
                      {chatTimeLabel(item.createdAt || "")}
                    </div>
                  )}
                  <div
                    className={`flex items-end gap-2 ${item.role === "user" ? "justify-end" : "justify-start"}`}
                  >
                    {item.role !== "user" && (
                      <span className="grid size-8 shrink-0 place-items-center rounded-md bg-brand-soft text-xs font-semibold text-brand">
                        {selected?.name.slice(0, 1)}
                      </span>
                    )}
                    <div className="max-w-[75%] space-y-2">
                      {item.content || item.status === "generating" ? (
                        <div
                          className={`whitespace-pre-wrap rounded-xl px-3.5 py-2.5 text-sm leading-6 shadow-sm ${item.role === "user" ? "rounded-br-sm bg-[#95ec69] text-[#17300f]" : "rounded-bl-sm bg-white text-[#252525]"}`}
                        >
                          {item.content || (item.status === "generating" ? "正在回复…" : "")}
                        </div>
                      ) : null}
                      {item.role === "assistant" && item.sendSticker && item.stickerUrl ? (
                        <div className="rounded-xl bg-white p-2 shadow-sm">
                          <img
                            src={kernelUrl(item.stickerUrl)}
                            alt={item.stickerType ? `${item.stickerType}表情` : "角色表情"}
                            className="max-h-44 max-w-44 rounded-lg object-contain"
                          />
                        </div>
                      ) : null}
                    </div>
                    {item.role === "user" && (
                      <span className="grid size-8 shrink-0 place-items-center rounded-md bg-[#d7e8c5] text-xs text-[#4b6940]">
                        我
                      </span>
                    )}
                  </div>
                </div>
              ))}
              <div ref={messagesEndRef} aria-hidden="true" />
            </div>
                <div className="border-t bg-[#f7f7f7] p-4">
                  <form
                onSubmit={(event) => {
                  event.preventDefault();
                  void send();
                }}
                className="flex gap-2"
              >
                <input
                  value={input}
                  onChange={(event) => setInput(event.target.value)}
                  placeholder={`发消息给 ${selected?.name || "角色"}`}
                  className="min-w-0 flex-1 rounded-lg border-0 bg-white px-4 py-3 text-sm shadow-sm outline-none"
                />
                <button
                  disabled={busy || !input.trim()}
                  className="rounded-lg bg-[#07c160] p-3 text-white disabled:opacity-40"
                >
                  <MessageCircle className="size-4" />
                </button>
              </form>
            </div>
          </>
        ) : (
          <div className="grid min-h-0 flex-1 place-items-center p-8 text-center">
            <div>
              <MessageCircle className="mx-auto size-10 text-brand" />
              <p className="mt-3 text-sm text-muted-foreground">
                选择左侧角色，开始唯一会话。
              </p>
              {selected && !selected.hasSession && (
                <button
                  type="button"
                  onClick={() => void openContact(selected)}
                  className="mt-4 rounded-lg bg-brand px-4 py-2 text-sm font-medium text-white"
                >
                  新建会话
                </button>
              )}
            </div>
          </div>
        )}
        {selected?.source === "plot" && session && !session.userSetting && (
          <button
            type="button"
            onClick={() => {
              setRelationDraft("");
              setRelationDialog(true);
            }}
            className="border-t bg-amber-50 px-4 py-2 text-left text-sm text-amber-700"
          >
            尚未设置关系标签，点击设置你与该角色的关系。
          </button>
        )}
        {error && (
          <p className="border-t bg-white px-4 py-2 text-sm text-destructive">
            {error}
          </p>
        )}
      </section>
      {createPickerOpen && (
        <div
          className="fixed inset-0 z-40 grid place-items-center bg-black/40 p-4"
          onClick={() => setCreatePickerOpen(false)}
        >
          <section
            className="w-full max-w-sm rounded-2xl border bg-workspace p-5 shadow-xl"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <h2 className="font-semibold">新建会话</h2>
              <button
                type="button"
                onClick={() => setCreatePickerOpen(false)}
                className="text-sm text-muted-foreground"
              >
                关闭
              </button>
            </div>
            <p className="mt-2 text-sm text-muted-foreground">
              选择一个尚未建立会话的角色。
            </p>
            <div className="mt-4 space-y-2">
              {contacts
                .filter((item) => !item.hasSession)
                .map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => {
                      setCreatePickerOpen(false);
                      void openContact(item);
                    }}
                    className="flex w-full items-center gap-3 rounded-lg border px-3 py-2 text-left hover:bg-hover"
                  >
                    <span className="grid size-9 place-items-center rounded-md bg-brand-soft text-sm font-semibold text-brand">
                      {item.name.slice(0, 1)}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium">
                        {item.name}
                      </span>
                      <span className="block text-xs text-muted-foreground">
                        {item.source === "plot" ? "剧情角色" : "素材角色"}
                      </span>
                    </span>
                  </button>
                ))}
              {!contacts.some((item) => !item.hasSession) && (
                <p className="py-5 text-center text-sm text-muted-foreground">
                  所有角色都已建立会话
                </p>
              )}
            </div>
          </section>
        </div>
      )}
      {relationDialog && selected && (
        <div
          className="fixed inset-0 z-50 grid place-items-center bg-black/40 p-4"
          onClick={() => setRelationDialog(false)}
        >
          <section
            className="w-full max-w-md rounded-2xl border bg-workspace p-5 shadow-xl"
            onClick={(event) => event.stopPropagation()}
          >
            <p className="text-xs font-semibold text-brand">查看角色</p>
            <h2 className="mt-1 text-xl font-semibold">{selected.name}</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              {selected.source === "plot"
                ? `剧情角色 · ${selected.workTitle || "未命名作品"}`
                : "素材角色"}
            </p>
            <div className="mt-4 space-y-2 text-sm">
              {selected.identity && (
                <p>
                  <span className="text-muted-foreground">身份：</span>
                  {selected.identity}
                </p>
              )}
              {selected.background && (
                <p>
                  <span className="text-muted-foreground">背景：</span>
                  {selected.background}
                </p>
              )}
              {selected.personality && (
                <p>
                  <span className="text-muted-foreground">性格：</span>
                  {selected.personality}
                </p>
              )}
              {selected.speechStyle && (
                <p>
                  <span className="text-muted-foreground">口吻：</span>
                  {selected.speechStyle}
                </p>
              )}
            </div>
            <label className="mt-5 block text-sm">
              关系标签
              <input
                value={relationDraft}
                onChange={(event) => setRelationDraft(event.target.value)}
                placeholder="例如：老师、故人、朋友"
                className="mt-1 w-full rounded-lg border bg-surface px-3 py-2"
              />
            </label>
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setRelationDialog(false)}
                className="rounded-lg border px-4 py-2 text-sm"
              >
                取消
              </button>
              <button
                type="button"
                disabled={busy || !session}
                onClick={() => void saveRelation()}
                className="rounded-lg bg-brand px-4 py-2 text-sm text-white disabled:opacity-50"
              >
                保存
              </button>
            </div>
          </section>
        </div>
      )}
      {createContact && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/40 p-4">
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void create();
            }}
            className="w-full max-w-md rounded-2xl border bg-workspace p-5 shadow-xl"
          >
            <p className="text-xs font-semibold text-brand">新建会话</p>
            <h2 className="mt-1 text-xl font-semibold">
              与 {createContact.name} 聊天
            </h2>
            <label className="mt-5 block text-sm">
              当前聊天设定
              <textarea
                value={userSetting}
                onChange={(event) => setUserSetting(event.target.value)}
                placeholder="例如：陌生人、故人、师徒或旧友"
                rows={3}
                className="mt-1 w-full rounded-lg border bg-surface px-3 py-2"
              />
            </label>
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setCreateContact(null)}
                className="rounded-lg border px-4 py-2 text-sm"
              >
                取消
              </button>
              <button
                disabled={busy}
                className="rounded-lg bg-brand px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
              >
                创建唯一会话
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
