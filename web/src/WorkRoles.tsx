import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  ImagePlus,
  MessageCircle,
  Search,
  RotateCcw,
  Send,
  Sparkles,
  Trash2,
  UserPlus,
} from "lucide-react";
import {
  kernelDelete,
  kernelGet,
  kernelPatch,
  kernelPost,
  kernelStreamPost,
  kernelUpload,
  kernelUrl,
} from "./lib/kernel-api";
import { RoleChatWorkspace } from "./RoleChatWorkspace";

type Role = {
  id: string;
  name: string;
  aliases: string[];
  identity: string;
  personality: string;
  speechStyle: string;
  appearance: string;
  background: string;
  memoryChapter: number;
  sourceKind: "source" | "material";
  imageUrl: string;
  hasChat: boolean;
  updatedAt?: string;
  chatUpdatedAt?: string;
  extractionStatus?: "idle" | "queued" | "running" | "completed" | "failed";
  extractionStage?: string;
  extractionError?: string;
  stickerCategories: StickerCategory[];
};
type StickerAsset = { id: string; category: string; originalName: string; imageUrl: string; mimeType: string; enabled: boolean };
type StickerCategory = { id: string; name: string; description: string; images: StickerAsset[] };
type Segment = { sequence: number; title: string };
type Page = { items: Segment[]; totalPages: number };
type Chat = {
  id: string;
  userSetting: string;
  turn: number;
  updatedAt?: string;
  history: { role: "user" | "assistant"; content: string; status?: string }[];
};
type Evidence = { sequence: number; title: string };
type Draft = Omit<Role, "id" | "imageUrl" | "hasChat" | "sourceKind" | "stickerCategories">;

const empty: Draft = {
  name: "",
  aliases: [],
  identity: "",
  personality: "",
  speechStyle: "",
  appearance: "",
  background: "",
  memoryChapter: 0,
};
const failure = (error: unknown) =>
  error instanceof Error ? error.message : "操作失败，请重试";
const aliasesText = (aliases: string[]) => aliases.join("、");
const parseAliases = (value: string) => [
  ...new Set(
    value
      .split(/[、,，\n]/)
      .map((item) => item.trim())
      .filter(Boolean),
  ),
];

export function WorkRoles({
  workId,
  imported,
  initialChat = false,
  initialRoleId = "",
  chatMode,
  onChatModeChange,
}: {
  workId: string;
  imported: boolean;
  initialChat?: boolean;
  initialRoleId?: string;
  chatMode?: boolean;
  onChatModeChange?: (active: boolean) => void;
}) {
  const [roles, setRoles] = useState<Role[]>([]);
  const [segments, setSegments] = useState<Segment[]>([]);
  const [selected, setSelected] = useState<Role | null>(null);
  const [creating, setCreating] = useState(false);
  const [createDialog, setCreateDialog] = useState(false);
  const [roleTab, setRoleTab] = useState<"create" | "chat">(initialChat ? "chat" : "create");
  const [chatDialog, setChatDialog] = useState(false);
  const [resetDialog, setResetDialog] = useState(false);
  const [deleteChatDialog, setDeleteChatDialog] = useState(false);
  const [chatRoleId, setChatRoleId] = useState("");
  const [userSetting, setUserSetting] = useState("");
  const [editingUserSetting, setEditingUserSetting] = useState(false);
  const [draft, setDraft] = useState<Draft>(empty);
  const [chat, setChat] = useState<Chat | null>(null);
  const [input, setInput] = useState("");
  const [roleSearch, setRoleSearch] = useState("");
  const [aliasInput, setAliasInput] = useState("");
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<{ url: string; title: string } | null>(
    null,
  );
  const [stickerRole, setStickerRole] = useState<Role | null>(null);
  const [stickerCategory, setStickerCategory] = useState("卖萌");
  const [newStickerCategory, setNewStickerCategory] = useState("");
  const [newStickerDescription, setNewStickerDescription] = useState("");
  const stickerUploadRef = useRef<HTMLInputElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const chatHistoryRef = useRef<HTMLDivElement>(null);
  const selectedIdRef = useRef<string | null>(null);

  selectedIdRef.current = selected?.id || null;

  useEffect(() => {
    if (chatMode === undefined) return;
    setRoleTab(chatMode ? "chat" : "create");
  }, [chatMode]);

  const load = async () => {
    const items = await kernelGet<Role[]>(`/api/works/${workId}/roles`);
    setRoles(items);
    const selectedId = selectedIdRef.current;
    if (selectedId) {
      const next = items.find((item) => item.id === selectedId) || null;
      setSelected(next);
      if (next && (next.extractionStatus === "queued" || next.extractionStatus === "running" || next.extractionStatus === "completed")) {
        setDraft({
          name: next.name,
          aliases: next.aliases || [],
          identity: next.identity || "",
          personality: next.personality || "",
          speechStyle: next.speechStyle || "",
          appearance: next.appearance || "",
          background: next.background || "",
          memoryChapter: next.memoryChapter,
        });
        setAliasInput(aliasesText(next.aliases || []));
      }
    }
    return items;
  };

  const extractionPending = roles.some(
    (role) =>
      role.extractionStatus === "queued" || role.extractionStatus === "running",
  );

  useEffect(() => {
    if (!extractionPending) return;
    const timer = window.setInterval(() => {
      void load().catch((reason) => setError(failure(reason)));
    }, 1500);
    return () => window.clearInterval(timer);
  }, [extractionPending, workId]);

  useEffect(() => {
    if (roleTab !== "chat" || selected || !initialRoleId || !roles.length) return;
    const target = roles.find((role) => role.id === initialRoleId && role.hasChat);
    if (target) void select(target, "chat");
  }, [roleTab, selected?.id, initialRoleId, roles]);
  useEffect(() => {
    void load().catch((reason) => setError(failure(reason)));
  }, [workId]);
  useEffect(() => {
    if (!imported) return;
    const fetchSegments = async () => {
      const first = await kernelGet<Page>(
        `/api/works/${workId}/segments?page=1&page_size=50`,
      );
      let items = first.items;
      for (let page = 2; page <= first.totalPages; page += 1)
        items = items.concat(
          (
            await kernelGet<Page>(
              `/api/works/${workId}/segments?page=${page}&page_size=50`,
            )
          ).items,
        );
      setSegments(items);
    };
    void fetchSegments().catch((reason) => setError(failure(reason)));
  }, [workId, imported]);
  useEffect(() => {
    if (roleTab !== "chat" || !selected?.hasChat) return;
    void kernelGet<Chat>(`/api/works/${workId}/roles/${selected.id}/chat`)
      .then(setChat)
      .catch((reason) => setError(failure(reason)));
  }, [roleTab, selected?.id, selected?.hasChat, workId]);

  const beginCreate = () => {
    setRoleTab("create");
    onChatModeChange?.(false);
    setSelected(null);
    setCreating(false);
    setCreateDialog(true);
    setDraft({
      ...empty,
      memoryChapter: imported ? segments.at(-1)?.sequence || 0 : 0,
    });
    setAliasInput("");
    setChat(null);
    setEvidence([]);
    setError("");
  };

  const switchRoleTab = (tab: "create" | "chat") => {
    if (tab === roleTab) return;
    const first =
      tab === "chat"
        ? [...roles]
            .filter((role) => role.hasChat)
            .sort(
              (left, right) =>
                (Date.parse(right.chatUpdatedAt || "") || 0) -
                (Date.parse(left.chatUpdatedAt || "") || 0),
            )[0]
        : [...roles].sort(
            (left, right) =>
              (Date.parse(right.updatedAt || "") || 0) -
              (Date.parse(left.updatedAt || "") || 0),
          )[0];
    setRoleTab(tab);
    onChatModeChange?.(tab === "chat");
    setSelected(null);
    setCreating(false);
    setDraft(empty);
    setAliasInput("");
    setEvidence([]);
    setChat(null);
    setInput("");
    setEditingUserSetting(false);
    setError("");
    if (first) void select(first, tab);
  };

  const enterChatMode = () => {
    onChatModeChange?.(true);
    setRoleTab("chat");
  };

  const leaveChatMode = () => {
    setRoleTab("create");
    setSelected(null);
    setCreating(false);
    setChat(null);
    setInput("");
    setError("");
    onChatModeChange?.(false);
  };

  const select = async (role: Role, tab = roleTab) => {
    setSelected(role);
    setCreating(false);
    setDraft({
      name: role.name,
      aliases: role.aliases || [],
      identity: role.identity,
      personality: role.personality,
      speechStyle: role.speechStyle,
      appearance: role.appearance,
      background: role.background,
      memoryChapter: role.memoryChapter,
    });
    setAliasInput(aliasesText(role.aliases || []));
    setEvidence([]);
    setChat(
      tab === "chat" && role.hasChat
        ? await kernelGet<Chat>(`/api/works/${workId}/roles/${role.id}/chat`)
        : null,
    );
  };

  const retryExtraction = async (role: Role) => {
    try {
      setBusy(true);
      const next = await kernelPost<Role>(
        `/api/works/${workId}/roles/${role.id}/extract/retry`,
        {},
      );
      setRoles((current) =>
        current.map((item) => (item.id === next.id ? next : item)),
      );
      if (selected?.id === next.id) setSelected(next);
      setError("");
    } catch (reason) {
      setError(failure(reason));
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (
      roleTab !== "create" ||
      selected ||
      creating ||
      createDialog ||
      roles.length === 0
    )
      return;
    const first = [...roles].sort(
      (left, right) =>
        (Date.parse(right.updatedAt || "") || 0) -
        (Date.parse(left.updatedAt || "") || 0),
    )[0];
    if (first) void select(first, "create");
  }, [roleTab, selected?.id, creating, createDialog, roles]);

  useLayoutEffect(() => {
    if (roleTab !== "chat" || !chat) return;
    const scrollToLatest = () => {
      const history = chatHistoryRef.current;
      if (history)
        history.scrollTo({ top: history.scrollHeight, behavior: "auto" });
    };
    scrollToLatest();
    const frame = window.requestAnimationFrame(scrollToLatest);
    const timer = window.setTimeout(scrollToLatest, 80);
    return () => {
      window.cancelAnimationFrame(frame);
      window.clearTimeout(timer);
    };
  }, [roleTab, chat?.id, chat?.history.length, chat?.history.at(-1)?.content]);

  const extract = async () => {
    if (!draft.name.trim() || !draft.memoryChapter) return;
    try {
      setBusy(true);
      const result = await kernelPost<Role>(
        `/api/works/${workId}/roles/extract`,
        {
          name: draft.name.trim(),
          aliases: parseAliases(aliasInput),
          memory_chapter: draft.memoryChapter,
        },
      );
      const items = await load();
      const created = items.find((item) => item.id === result.id) || result;
      setSelected(created);
      setDraft({
        name: created.name,
        aliases: created.aliases || [],
        identity: created.identity || "",
        personality: created.personality || "",
        speechStyle: created.speechStyle || "",
        appearance: created.appearance || "",
        background: created.background || "",
        memoryChapter: created.memoryChapter,
      });
      setAliasInput(aliasesText(created.aliases || []));
      setEvidence([]);
      setCreating(false);
      setCreateDialog(false);
      setError("");
    } catch (reason) {
      setError(failure(reason));
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    try {
      setBusy(true);
      const memoryChanged = Boolean(
        selected &&
          selected.sourceKind === "source" &&
          Number(draft.memoryChapter) !== selected.memoryChapter,
      );
      const payload = {
        ...draft,
        aliases: parseAliases(aliasInput),
        memory_chapter: Number(draft.memoryChapter),
        speech_style: draft.speechStyle,
      };
      const role = selected
        ? await kernelPatch<Role>(
            `/api/works/${workId}/roles/${selected.id}`,
            payload,
          )
        : await kernelPost<Role>(`/api/works/${workId}/roles`, payload);
      const items = await load();
      const savedRole = items.find((item) => item.id === role.id) || role;
      await select(savedRole);
      if (memoryChanged && savedRole.sourceKind === "source") {
        const shouldExtract = window.confirm(
          "记忆截至章节已修改。是否立即按新的章节范围重新提取角色信息？",
        );
        if (shouldExtract) {
          const next = await kernelPost<Role>(
            `/api/works/${workId}/roles/${savedRole.id}/extract/retry`,
            {},
          );
          setRoles((current) =>
            current.map((item) => (item.id === next.id ? next : item)),
          );
          setSelected(next);
          setError("");
        }
      }
      setError("");
    } catch (reason) {
      setError(failure(reason));
    } finally {
      setBusy(false);
    }
  };

  const upload = async (file: File) => {
    if (!selected) return;
    try {
      const form = new FormData();
      form.append("file", file);
      const role = await kernelUpload<Role>(
        `/api/works/${workId}/roles/${selected.id}/image`,
        form,
      );
      await load();
      setSelected(role);
    } catch (reason) {
      setError(failure(reason));
    }
  };

  const updateStickerRole = (updater: (role: Role) => Role) => {
    setStickerRole((current) => current ? updater(current) : current);
    setRoles((current) => current.map((item) => item.id === stickerRole?.id ? updater(item) : item));
  };
  const createStickerCategory = async () => {
    if (!stickerRole || !newStickerCategory.trim()) return;
    try {
      const created = await kernelPost<StickerCategory>(`/api/works/${workId}/roles/${stickerRole.id}/sticker-categories`, { name: newStickerCategory.trim(), description: newStickerDescription.trim() });
      updateStickerRole((role) => ({ ...role, stickerCategories: [...role.stickerCategories, created] }));
      setStickerCategory(created.name); setNewStickerCategory(""); setNewStickerDescription("");
    } catch (reason) { setError(failure(reason)); }
  };
  const uploadStickers = async (files: FileList | null) => {
    if (!stickerRole || !files?.length) return;
    try {
      setBusy(true);
      const uploaded: StickerAsset[] = [];
      for (const file of Array.from(files)) {
        const form = new FormData(); form.append("category", stickerCategory); form.append("file", file);
        uploaded.push(await kernelUpload<StickerAsset>(`/api/works/${workId}/roles/${stickerRole.id}/stickers`, form));
      }
      updateStickerRole((role) => ({ ...role, stickerCategories: role.stickerCategories.map((item) => item.name === stickerCategory ? { ...item, images: [...item.images, ...uploaded] } : item) }));
    } catch (reason) { setError(failure(reason)); } finally { setBusy(false); }
  };
  const deleteSticker = async (asset: StickerAsset) => {
    if (!stickerRole || !window.confirm(`删除表情包「${asset.originalName || asset.category}」？`)) return;
    try {
      setBusy(true); await kernelDelete(`/api/works/${workId}/roles/${stickerRole.id}/stickers/${asset.id}`);
      updateStickerRole((role) => ({ ...role, stickerCategories: role.stickerCategories.map((item) => ({ ...item, images: item.images.filter((image) => image.id !== asset.id) })) }));
    } catch (reason) { setError(failure(reason)); } finally { setBusy(false); }
  };

  const openPet = () => {
    if (!selected?.imageUrl) {
      setError("请先上传角色参考图，再生成桌宠。");
      return;
    }
    const url = new URL("desktop-pet/pet.html", window.location.href);
    url.searchParams.set("name", selected.name);
    url.searchParams.set("image", kernelUrl(selected.imageUrl));
    window.open(
      url.toString(),
      `role-pet-${selected.id}`,
      "width=350,height=520",
    );
  };

  const reset = async () => {
    if (!selected || !chat) return;
    try {
      setBusy(true);
      if (userSetting !== chat.userSetting)
        await kernelPatch<Chat>(
          `/api/works/${workId}/roles/${selected.id}/chat`,
          { user_setting: userSetting },
        );
      const next = await kernelPost<Chat>(
        `/api/works/${workId}/roles/${selected.id}/chat/reset`,
        {},
      );
      setChat(next);
      setRoles((current) =>
        current.map((role) =>
          role.id === selected.id
            ? { ...role, chatUpdatedAt: next.updatedAt }
            : role,
        ),
      );
      setEditingUserSetting(false);
      setResetDialog(false);
    } catch (reason) {
      setError(failure(reason));
    } finally {
      setBusy(false);
    }
  };

  const deleteChat = async () => {
    if (!selected || !chat) return;
    try {
      setBusy(true);
      await kernelDelete(`/api/works/${workId}/roles/${selected.id}/chat`);
      setRoles((current) =>
        current.map((role) =>
          role.id === selected.id
            ? { ...role, hasChat: false, chatUpdatedAt: undefined }
            : role,
        ),
      );
      setSelected(null);
      setDraft(empty);
      setChat(null);
      setInput("");
      setUserSetting("");
      setEditingUserSetting(false);
      setDeleteChatDialog(false);
      setError("");
    } catch (reason) {
      setError(failure(reason));
    } finally {
      setBusy(false);
    }
  };

  const createChat = async () => {
    if (!chatRoleId) return;
    try {
      setBusy(true);
      const next = await kernelPost<Chat>(
        `/api/works/${workId}/roles/${chatRoleId}/chat`,
        { user_setting: userSetting },
      );
      const role = roles.find((item) => item.id === chatRoleId);
      if (role) {
        setSelected({ ...role, hasChat: true, chatUpdatedAt: next.updatedAt });
        setDraft({
          name: role.name,
          aliases: role.aliases || [],
          identity: role.identity,
          personality: role.personality,
          speechStyle: role.speechStyle,
          appearance: role.appearance,
          background: role.background,
          memoryChapter: role.memoryChapter,
        });
      }
      setChat(next);
      setChatDialog(false);
      setUserSetting("");
      await load();
    } catch (reason) {
      setError(failure(reason));
    } finally {
      setBusy(false);
    }
  };

  const saveUserSetting = async () => {
    if (!selected || !chat) return;
    try {
      setBusy(true);
      const next = await kernelPatch<Chat>(
        `/api/works/${workId}/roles/${selected.id}/chat`,
        { user_setting: userSetting },
      );
      setChat(next);
      setRoles((current) =>
        current.map((role) =>
          role.id === selected.id
            ? { ...role, chatUpdatedAt: next.updatedAt }
            : role,
        ),
      );
      setEditingUserSetting(false);
    } catch (reason) {
      setError(failure(reason));
    } finally {
      setBusy(false);
    }
  };

  const send = async () => {
    if (!selected || !chat || !input.trim()) return;
    const message = input.trim();
    setInput("");
    setBusy(true);
    setChat((current) =>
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
      const result = await kernelStreamPost<Chat>(
        `/api/works/${workId}/roles/${selected.id}/chat/turn`,
        { message },
        (chunk) =>
          setChat((current) =>
            current
              ? {
                  ...current,
                  history: current.history.map((item, index, rows) =>
                    index === rows.length - 1
                      ? { ...item, content: item.content + chunk }
                      : item,
                  ),
                }
              : current,
          ),
      );
      setChat(result);
      setRoles((current) =>
        current.map((role) =>
          role.id === selected.id
            ? { ...role, chatUpdatedAt: result.updatedAt }
            : role,
        ),
      );
    } catch (reason) {
      setError(failure(reason));
      setChat((current) =>
        current
          ? { ...current, history: current.history.slice(0, -2) }
          : current,
      );
      setInput(message);
    } finally {
      setBusy(false);
    }
  };

  const editing =
    roleTab === "create" ? creating || !!selected : !!(selected && chat);
  const extracting =
    selected?.extractionStatus === "queued" || selected?.extractionStatus === "running";
  const byUpdatedAt = (
    left: Role,
    right: Role,
    field: "updatedAt" | "chatUpdatedAt",
  ) =>
    (Date.parse(right[field] || "") || 0) -
    (Date.parse(left[field] || "") || 0);
  const listedRoles =
    roleTab === "chat"
      ? roles
          .filter((role) => role.hasChat)
          .sort((left, right) => byUpdatedAt(left, right, "chatUpdatedAt"))
      : [...roles].sort((left, right) => byUpdatedAt(left, right, "updatedAt"));
  const visibleRoles = listedRoles.filter((role) =>
    role.name.toLocaleLowerCase().includes(roleSearch.trim().toLocaleLowerCase()),
  );
  if (String(roleTab) === "chat") {
    return <RoleChatWorkspace workId={workId} onBack={leaveChatMode} />;
  }
  return (
    <section className="space-y-5">
      <nav className="flex flex-wrap gap-2" aria-label="角色功能">
        <button
          type="button"
          onClick={() => switchRoleTab("create")}
          className={`rounded-lg border px-4 py-2 text-sm transition-colors ${roleTab === "create" ? "border-brand-border bg-brand-soft font-semibold text-brand" : "border-border bg-workspace text-muted-foreground hover:bg-hover"}`}
        >
          新增角色
        </button>
      </nav>
      <div className={`grid gap-0 overflow-hidden rounded-[18px] border ${roleTab === "chat" ? "xl:grid-cols-[330px_minmax(0,1fr)]" : "xl:grid-cols-[250px_minmax(0,1fr)]"}`}>
        <aside className={roleTab === "chat" ? "bg-[#e7e8eb] p-4" : "bg-workspace p-4"}>
          {roleTab === "chat" ? <div className="flex items-center gap-2"><label className="flex min-w-0 flex-1 items-center gap-2 rounded-lg bg-white/80 px-3 py-2 text-sm text-muted-foreground shadow-sm"><Search className="size-4" /><input value={roleSearch} onChange={(event) => setRoleSearch(event.target.value)} placeholder="搜索角色" className="min-w-0 flex-1 bg-transparent outline-none placeholder:text-muted-foreground" /></label><button type="button" title="新建会话" onClick={() => { setChatRoleId(""); setUserSetting(""); setChatDialog(true); }} className="grid size-9 shrink-0 place-items-center rounded-lg bg-white/80 text-foreground shadow-sm hover:bg-white"><UserPlus className="size-4" /></button></div> : <div className="flex gap-2"><button type="button" onClick={beginCreate} className="flex min-w-0 flex-1 items-center justify-center gap-2 rounded-lg border border-dashed border-brand-border bg-brand-soft px-3 py-2 text-sm font-medium text-brand"><UserPlus className="size-4" />新建角色卡</button><button type="button" onClick={enterChatMode} className="inline-flex items-center justify-center gap-2 rounded-lg border border-brand-border bg-brand-soft px-3 py-2 text-sm font-medium text-brand"><MessageCircle className="size-4" />聊天</button></div>}
          <div className="mt-3 space-y-2">
            {visibleRoles.map((role) => (
              <button
                key={role.id}
                onClick={() => void select(role)}
                className={`flex w-full items-center gap-3 rounded-xl border p-3 text-left text-sm ${selected?.id === role.id ? (roleTab === "chat" ? "border-transparent bg-[#09b96b] text-white" : "border-brand-border bg-brand-soft") : (roleTab === "chat" ? "border-transparent bg-transparent hover:bg-white/70" : "border-border bg-workspace/40 hover:bg-hover")}`}
              >
                {role.imageUrl ? (
                  <img
                    src={kernelUrl(role.imageUrl)}
                    alt=""
                    className="size-11 rounded-lg object-cover"
                  />
                ) : (
                  <span className="grid size-11 place-items-center rounded-lg bg-brand-soft text-brand">
                    {role.name.slice(0, 1)}
                  </span>
                )}
                <span className="min-w-0 flex-1">
                  <span className="flex items-center justify-between gap-2"><span className="truncate font-medium">
                    {role.name}
                  </span><span className={`text-[11px] ${selected?.id === role.id && roleTab === "chat" ? "text-white/80" : "text-muted-foreground"}`}>{role.extractionStatus === "queued" || role.extractionStatus === "running" ? "提取中…" : roleTab === "chat" ? (role.chatUpdatedAt ? new Date(role.chatUpdatedAt).toLocaleDateString() : "") : ""}</span></span>
                  <span className={`mt-0.5 block truncate text-xs ${selected?.id === role.id && roleTab === "chat" ? "text-white/80" : "text-muted-foreground"}`}>{roleTab === "chat" ? "点击继续聊天" : role.aliases.length ? `别名：${aliasesText(role.aliases)}` : "作品设定"}</span>
                </span>
              </button>
            ))}
            {visibleRoles.length === 0 && (
              <div className="rounded-xl border border-dashed border-border px-3 py-5 text-center text-xs leading-5 text-muted-foreground">
                <p>{roleTab === "create" ? "还没有角色卡，点击“新建角色卡”开始创建。" : "还没有角色会话。点击“新建会话”开始聊天。"}</p>
              </div>
            )}
          </div>
        </aside>

        <main className={roleTab === "chat" ? "overflow-hidden rounded-[18px] border bg-[#f0f2f5] shadow-sm" : "rounded-[18px] border bg-workspace p-5"}>
          {!editing ? (
            <div className="grid min-h-80 place-items-center text-center">
              <div>
                <p className="text-sm text-muted-foreground">
                  {roleTab === "create"
                    ? "创建作品级角色卡，选择记忆边界后从原文提炼背景与外貌。"
                    : roles.length === 0
                      ? "先创建角色卡，再在这里开启角色的唯一会话。"
                      : "选择一个角色，设置聊天设定后开始会话。"}
                </p>
                {roleTab === "create" ? (
                  <div className="mt-4 flex flex-wrap justify-center gap-2"><button
                    onClick={beginCreate}
                    className="rounded-lg bg-foreground px-3 py-2 text-sm text-primary-foreground"
                  >
                    从原文创建角色卡
                  </button></div>
                ) : roles.length === 0 ? (
                  <button
                    onClick={() => switchRoleTab("create")}
                    className="mt-4 rounded-lg bg-foreground px-3 py-2 text-sm text-primary-foreground"
                  >
                    前往新增角色
                  </button>
                ) : (
                  <button
                    onClick={() => {
                      setChatRoleId("");
                      setUserSetting("");
                      setChatDialog(true);
                    }}
                    className="mt-4 rounded-lg bg-foreground px-3 py-2 text-sm text-primary-foreground"
                  >
                    新建会话
                  </button>
                )}
              </div>
            </div>
          ) : (
            <>
              <header
                className={
                  roleTab === "create"
                    ? "flex items-start justify-between gap-3"
                    : "hidden"
                }
              >
                <div>
                  <p className="text-xs font-semibold text-brand">
                    作品级角色卡
                  </p>
                  <h2 className="mt-1 flex items-center gap-2 text-xl font-semibold">
                    {draft.name}
                    {extracting && (
                      <span className="inline-flex items-center gap-1 rounded-full bg-brand-soft px-2 py-1 text-xs font-medium text-brand">
                        <span className="size-3 animate-spin rounded-full border-2 border-brand/30 border-t-brand" />
                        {selected?.extractionStage || "提取中"}
                      </span>
                    )}
                  </h2>
                  <p className="mt-1 text-sm text-muted-foreground">
                    {draft.aliases.length
                      ? `别名：${aliasesText(draft.aliases)}${draft.memoryChapter ? " · " : ""}`
                      : ""}
                    {draft.memoryChapter
                      ? `记忆截至第 ${draft.memoryChapter} 章`
                      : draft.aliases.length
                        ? ""
                        : "作品设定"}
                  </p>
                </div>
                {selected && !extracting && (
                  <div className="flex items-center gap-2">
                    <button type="button" onClick={() => { setStickerRole(selected); setStickerCategory(selected.stickerCategories?.[0]?.name || "卖萌"); }} className="inline-flex items-center gap-1 rounded-lg border px-3 py-1.5 text-xs text-brand hover:bg-brand-soft"><ImagePlus className="size-3.5" />表情包</button>
                    <span className="text-xs text-muted-foreground">修改内容后会自动保存</span>
                  </div>
                )}
              </header>
              {roleTab === "create" && evidence.length > 0 && (
                <p className="mt-4 rounded-lg border border-brand-border bg-brand-soft px-3 py-2 text-xs text-muted-foreground">
                  提取依据：
                  {evidence
                    .map(
                      (item) =>
                        `第 ${item.sequence} 章${item.title ? `《${item.title}》` : ""}`,
                    )
                    .join("、")}
                </p>
              )}

              {selected?.extractionStatus === "failed" && (
                <div className="mt-4 flex items-center justify-between gap-3 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-sm">
                  <span className="text-destructive">
                    {selected.extractionError || "角色信息提取失败"}
                  </span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void retryExtraction(selected)}
                    className="shrink-0 rounded-lg border border-destructive/30 px-3 py-1.5 text-xs font-medium text-destructive hover:bg-destructive/10 disabled:opacity-50"
                  >
                    重新提取
                  </button>
                </div>
              )}

              <div
                className={
                  roleTab === "create"
                    ? "mt-5 grid gap-3 sm:grid-cols-2"
                    : "hidden"
                }
              >
                {(["background", "appearance"] as const).map((key) => (
                  <label key={key} className="text-sm">
                    {key === "background" ? "背景" : "外貌"}
                      <textarea
                        value={draft[key]}
                      onChange={(event) =>
                        setDraft({ ...draft, [key]: event.target.value })
                      }
                      onBlur={() => {
                        if (selected && !extracting) void save();
                      }}
                      rows={4}
                        disabled={extracting}
                        className="mt-1 w-full rounded-lg border bg-surface px-3 py-2 disabled:cursor-wait disabled:opacity-60"
                    />
                  </label>
                ))}
              </div>
              {roleTab === "create" && imported && (
                <label className="mt-4 block max-w-md text-sm">
                  记忆截至章节
                  <select
                    value={draft.memoryChapter}
                    disabled={extracting}
                    onChange={(event) =>
                      setDraft({
                        ...draft,
                        memoryChapter: Number(event.target.value),
                      })
                    }
                    onBlur={() => {
                      if (selected && !extracting) void save();
                    }}
                    className="mt-1 w-full rounded-lg border bg-surface px-3 py-2 disabled:cursor-wait disabled:opacity-60"
                  >
                    <option value={0}>请选择章节</option>
                    {segments.map((segment) => (
                      <option key={segment.sequence} value={segment.sequence}>
                        第 {segment.sequence} 章结束 · {segment.title}
                      </option>
                    ))}
                  </select>
                </label>
              )}

              {selected && (
                <div
                  className={
                    roleTab === "create"
                      ? "mt-5 flex items-center gap-3 border-t pt-5"
                      : "hidden"
                  }
                >
                  {selected.imageUrl ? (
                    <button
                      type="button"
                      title="查看参考图"
                      onClick={() =>
                        setPreview({
                          url: selected.imageUrl,
                          title: selected.name,
                        })
                      }
                    >
                      <img
                        src={kernelUrl(selected.imageUrl)}
                        alt={selected.name}
                        className="size-16 rounded-xl object-cover"
                      />
                    </button>
                  ) : (
                    <div className="grid size-16 place-items-center rounded-xl bg-brand-soft text-brand">
                      <ImagePlus />
                    </div>
                  )}
                  <button
                    onClick={() => fileRef.current?.click()}
                    className="rounded-lg border px-3 py-2 text-sm"
                  >
                    上传参考图
                  </button>
                  <button
                    type="button"
                    onClick={openPet}
                    className="inline-flex items-center gap-2 rounded-lg border border-brand-border bg-brand-soft px-3 py-2 text-sm font-medium text-brand"
                  >
                    <Sparkles className="size-4" />
                    生成桌宠
                  </button>
                  <input
                    ref={fileRef}
                    type="file"
                    accept="image/jpeg,image/png,image/webp,image/gif"
                    hidden
                    onChange={(event) => {
                      const file = event.target.files?.[0];
                      event.currentTarget.value = "";
                      if (file) void upload(file);
                    }}
                  />
                </div>
              )}

              <div className={roleTab === "chat" ? "" : "hidden"}>
                <div className="flex items-center justify-between gap-3 border-b bg-[#f7f7f7] px-5 py-3">
                  <div className="flex min-w-0 items-center gap-3">
                    {selected?.imageUrl ? <img src={kernelUrl(selected.imageUrl)} alt="" className="size-10 rounded-md object-cover" /> : <span className="grid size-10 shrink-0 place-items-center rounded-md bg-brand-soft text-lg font-semibold text-brand">{(selected?.name || draft.name || "角").slice(0, 1)}</span>}
                    <div className="min-w-0">
                      <h3 className="truncate font-semibold">{selected?.name || draft.name}</h3>
                      <p className="text-xs text-muted-foreground">在线 · 唯一会话</p>
                    </div>
                  </div>
                  <div className="flex shrink-0 gap-2">
                  {chat &&
                      (editingUserSetting ? (
                        <div className="mt-2 flex gap-2">
                          <input
                            value={userSetting}
                            onChange={(event) =>
                              setUserSetting(event.target.value)
                            }
                            placeholder="例如：故人"
                            className="min-w-0 rounded-lg border bg-surface px-3 py-1.5 text-sm"
                          />
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void saveUserSetting()}
                            className="rounded-lg bg-foreground px-3 py-1.5 text-sm text-primary-foreground"
                          >
                            保存
                          </button>
                        </div>
                      ) : (
                        <p className="mt-1 text-sm text-muted-foreground">
                          用户设定：{chat.userSetting || "未设置"}{" "}
                          <button
                            type="button"
                            onClick={() => {
                              setUserSetting(chat.userSetting);
                              setEditingUserSetting(true);
                            }}
                            className="ml-1 text-brand hover:underline"
                          >
                            修改
                          </button>
                        </p>
                      ))}
                  {selected && chat && (
                    <div className="flex gap-2">
                      <button
                        onClick={() => {
                          setUserSetting(chat.userSetting);
                          setResetDialog(true);
                        }}
                        className="inline-flex items-center gap-1 rounded-lg border px-3 py-2 text-sm text-destructive"
                      >
                        <RotateCcw className="size-4" />
                        重置
                      </button>
                      <button
                        onClick={() => setDeleteChatDialog(true)}
                        className="inline-flex items-center gap-1 rounded-lg border px-3 py-2 text-sm text-destructive"
                      >
                        <Trash2 className="size-4" />
                        删除会话
                      </button>
                    </div>
                  )}
                  </div>
                </div>
                {selected && chat ? (
                  <>
                    <div
                      ref={chatHistoryRef}
                      className="h-[min(62vh,560px)] space-y-4 overflow-auto bg-[radial-gradient(#d9d9d9_0.7px,transparent_0.7px)] bg-[size:14px_14px] px-5 py-5"
                    >
                      {chat.history.length
                        ? chat.history.map((row, index) => (
                            <div
                              key={index}
                              className={`flex items-end gap-2 ${row.role === "user" ? "justify-end" : "justify-start"}`}
                            >
                              {row.role !== "user" && (selected.imageUrl ? <img src={kernelUrl(selected.imageUrl)} alt="" className="size-8 shrink-0 rounded-md object-cover" /> : <span className="grid size-8 shrink-0 place-items-center rounded-md bg-brand-soft text-xs font-semibold text-brand">{selected.name.slice(0, 1)}</span>)}
                              <p className={`max-w-[75%] whitespace-pre-wrap rounded-xl px-3.5 py-2.5 text-sm leading-6 shadow-sm ${row.role === "user" ? "rounded-br-sm bg-[#95ec69] text-[#17300f]" : "rounded-bl-sm bg-white text-[#252525]"}`}>
                                {row.content || <span className="inline-flex items-center gap-1 text-muted-foreground"><i className="size-1.5 animate-pulse rounded-full bg-current" /><i className="size-1.5 animate-pulse rounded-full bg-current [animation-delay:120ms]" /><i className="size-1.5 animate-pulse rounded-full bg-current [animation-delay:240ms]" /></span>}
                              </p>
                              {row.role === "user" && <span className="grid size-8 shrink-0 place-items-center rounded-md bg-[#d7e8c5] text-xs text-[#4b6940]">我</span>}
                            </div>
                          ))
                        : null}
                    </div>
                    <div className="flex gap-2 border-t bg-[#f7f7f7] p-4">
                      <input
                        value={input}
                        onChange={(event) => setInput(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") void send();
                        }}
                        placeholder={`发消息给 ${selected.name}`}
                        className="min-w-0 flex-1 rounded-lg border-0 bg-white px-4 py-3 text-sm shadow-sm outline-none ring-0"
                      />
                      <button
                        disabled={busy || !input.trim()}
                        onClick={() => void send()}
                        className="rounded-lg bg-[#07c160] px-4 text-white shadow-sm disabled:opacity-40"
                      >
                        <Send className="size-4" />
                      </button>
                    </div>
                  </>
                ) : (
                  <p className="mt-4 text-sm text-muted-foreground">
                    选择已有会话，或点击“新建会话”开始聊天。
                  </p>
                )}
              </div>
            </>
          )}
          {error && <p className="mt-3 text-sm text-destructive">{error}</p>}
        </main>
        {stickerRole && (
          <div className="fixed inset-0 z-[70] grid place-items-center bg-black/40 p-4" onMouseDown={() => setStickerRole(null)}>
            <section className="max-h-[88vh] w-full max-w-3xl overflow-auto rounded-[22px] border bg-workspace p-6 shadow-xl" onMouseDown={(event) => event.stopPropagation()}>
              <div className="flex items-center justify-between gap-4"><div><h2 className="text-xl font-semibold">管理「{stickerRole.name}」表情包</h2><p className="mt-1 text-sm text-muted-foreground">分类没有图片时不会发送；每个分类支持多张图片。</p></div><button type="button" onClick={() => setStickerRole(null)} className="rounded-lg border px-3 py-1.5 text-sm">关闭</button></div>
              <div className="mt-5 rounded-xl border bg-surface p-3"><p className="text-sm font-medium">创建自定义分类</p><div className="mt-2 flex flex-wrap gap-2"><input value={newStickerCategory} onChange={(event) => setNewStickerCategory(event.target.value)} placeholder="分类名" className="min-w-32 flex-1 rounded-lg border bg-workspace px-3 py-2 text-sm" /><input value={newStickerDescription} onChange={(event) => setNewStickerDescription(event.target.value)} placeholder="分类描述（可选）" className="min-w-48 flex-[2] rounded-lg border bg-workspace px-3 py-2 text-sm" /><button type="button" disabled={busy || !newStickerCategory.trim()} onClick={() => void createStickerCategory()} className="rounded-lg border px-3 py-2 text-sm text-brand disabled:opacity-50">创建分类</button></div></div>
              <input ref={stickerUploadRef} type="file" accept="image/jpeg,image/png,image/webp,image/gif" multiple className="hidden" onChange={(event) => { void uploadStickers(event.target.files); event.currentTarget.value = ""; }} />
              <div className="mt-5 space-y-5">{stickerRole.stickerCategories.map((category) => <section key={category.id}><div className="flex items-center justify-between"><div><h3 className="font-medium">{category.name}</h3><p className="text-xs text-muted-foreground">{category.description || "自定义表情包分类"}</p></div><div className="flex items-center gap-2"><span className="text-xs text-muted-foreground">{category.images.length} 张{category.images.length === 0 ? "（不会发送）" : ""}</span><button type="button" title={`上传到${category.name}`} aria-label={`上传到${category.name}`} disabled={busy} onClick={() => { setStickerCategory(category.name); stickerUploadRef.current?.click(); }} className="rounded-md p-1.5 text-brand hover:bg-brand-soft disabled:opacity-50"><ImagePlus className="size-4" /></button></div></div><div className="mt-2 grid grid-cols-3 gap-3 sm:grid-cols-5">{category.images.map((asset) => <div key={asset.id} className="group relative rounded-lg border bg-surface p-2"><img src={kernelUrl(asset.imageUrl)} alt={asset.originalName || category.name} className="aspect-square w-full rounded object-contain" /><button type="button" title="删除表情包" onClick={() => void deleteSticker(asset)} className="absolute right-1 top-1 rounded-md bg-white/90 p-1 text-destructive opacity-0 shadow-sm transition-opacity group-hover:opacity-100"><Trash2 className="size-3.5" /></button></div>)}</div></section>)}</div>
            </section>
          </div>
        )}
        {preview && (
          <div
            className="fixed inset-0 z-[60] grid place-items-center bg-foreground/70 p-6"
            onMouseDown={() => setPreview(null)}
          >
            <figure
              className="max-h-full max-w-full"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <img
                src={kernelUrl(preview.url)}
                alt={preview.title}
                className="max-h-[82vh] max-w-[82vw] rounded-xl bg-workspace object-contain shadow-2xl"
              />
              <figcaption className="mt-3 text-center text-sm text-white">
                {preview.title} · 点击空白处关闭
              </figcaption>
            </figure>
          </div>
        )}
        {createDialog && (
          <div
            className="fixed inset-0 z-50 grid place-items-center bg-foreground/20 p-4"
            role="presentation"
            onMouseDown={() => setCreateDialog(false)}
          >
            <section
              role="dialog"
              aria-modal="true"
              aria-labelledby="create-role-title"
              className="w-full max-w-lg rounded-2xl border border-border bg-workspace p-5 shadow-xl"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <header className="flex items-start justify-between gap-4">
                <div>
                  <p className="text-xs font-semibold text-brand">新建角色卡</p>
                  <h2
                    id="create-role-title"
                    className="mt-1 text-xl font-semibold"
                  >
                    设置原文提取条件
                  </h2>
                  <p className="mt-1 text-sm text-muted-foreground">
                    背景与外貌会由原文提取生成，无需预先填写。
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setCreateDialog(false)}
                  className="rounded-md px-2 py-1 text-sm text-muted-foreground hover:bg-active"
                >
                  关闭
                </button>
              </header>
              <div className="mt-5 space-y-3">
                <label className="block text-sm">
                  名称
                  <input
                    value={draft.name}
                    onChange={(event) =>
                      setDraft({ ...draft, name: event.target.value })
                    }
                    maxLength={80}
                    className="mt-1 w-full rounded-lg border bg-surface px-3 py-2"
                  />
                </label>
                <label className="block text-sm">
                  别名
                  <input
                    value={aliasInput}
                    onChange={(event) => setAliasInput(event.target.value)}
                    placeholder="中英文逗号或顿号均可分隔"
                    className="mt-1 w-full rounded-lg border bg-surface px-3 py-2"
                  />
                </label>
                {imported && (
                  <label className="block text-sm">
                    记忆截至章节
                    <select
                      value={draft.memoryChapter}
                      disabled={extracting}
                      onChange={(event) =>
                        setDraft({
                          ...draft,
                          memoryChapter: Number(event.target.value),
                        })
                      }
                      className="mt-1 w-full rounded-lg border bg-surface px-3 py-2 disabled:cursor-wait disabled:opacity-60"
                    >
                      <option value={0}>请选择章节</option>
                      {segments.map((segment) => (
                        <option key={segment.sequence} value={segment.sequence}>
                          第 {segment.sequence} 章结束 · {segment.title}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </div>
              <footer className="mt-5 flex justify-end">
                <button
                  type="button"
                  disabled={
                    busy ||
                    !draft.name.trim() ||
                    (imported && !draft.memoryChapter)
                  }
                  onClick={() => void extract()}
                  className="inline-flex items-center gap-2 rounded-lg bg-brand px-3 py-2 text-sm font-medium text-brand-foreground disabled:opacity-50"
                >
                  <Sparkles className="size-4" />
                  从原文抽取
                </button>
              </footer>
            </section>
          </div>
        )}
        {chatDialog && (
          <div
            className="fixed inset-0 z-50 grid place-items-center bg-foreground/20 p-4"
            role="presentation"
            onMouseDown={() => setChatDialog(false)}
          >
            <section
              role="dialog"
              aria-modal="true"
              aria-labelledby="create-chat-title"
              className="w-full max-w-lg rounded-2xl border border-border bg-workspace p-5 shadow-xl"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <header>
                <p className="text-xs font-semibold text-brand">新建会话</p>
                <h2
                  id="create-chat-title"
                  className="mt-1 text-xl font-semibold"
                >
                  选择角色与聊天设定
                </h2>
              </header>
              <div className="mt-5 space-y-3">
                <label className="block text-sm">
                  角色
                  <select
                    value={chatRoleId}
                    onChange={(event) => setChatRoleId(event.target.value)}
                    className="mt-1 w-full rounded-lg border bg-surface px-3 py-2"
                  >
                    <option value="">请选择尚未建立会话的角色</option>
                    {roles
                      .filter((role) => !role.hasChat)
                      .map((role) => (
                        <option key={role.id} value={role.id}>
                          {role.name}
                        </option>
                      ))}
                  </select>
                </label>
                <label className="block text-sm">
                  用户设定
                  <textarea
                    value={userSetting}
                    onChange={(event) => setUserSetting(event.target.value)}
                    placeholder="例如：陌生人、故人、师徒或旧友"
                    rows={3}
                    className="mt-1 w-full rounded-lg border bg-surface px-3 py-2"
                  />
                </label>
              </div>
              <footer className="mt-5 flex justify-end">
                <button
                  type="button"
                  disabled={busy || !chatRoleId}
                  onClick={() => void createChat()}
                  className="rounded-lg bg-brand px-3 py-2 text-sm font-medium text-brand-foreground disabled:opacity-50"
                >
                  创建唯一会话
                </button>
              </footer>
            </section>
          </div>
        )}
        {deleteChatDialog && (
          <div
            className="fixed inset-0 z-50 grid place-items-center bg-foreground/20 p-4"
            role="presentation"
            onMouseDown={() => setDeleteChatDialog(false)}
          >
            <section
              role="dialog"
              aria-modal="true"
              aria-labelledby="delete-chat-title"
              className="w-full max-w-lg rounded-2xl border border-border bg-workspace p-5 shadow-xl"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <header>
                <p className="text-xs font-semibold text-destructive">
                  删除会话
                </p>
                <h2
                  id="delete-chat-title"
                  className="mt-1 text-xl font-semibold"
                >
                  删除与 {selected?.name} 的会话？
                </h2>
              </header>
              <p className="mt-3 text-sm text-muted-foreground">
                聊天记录与长期记忆将被永久删除，角色卡会保留。
              </p>
              <footer className="mt-6 flex items-center justify-end gap-3 border-t border-border pt-4">
                <button
                  type="button"
                  onClick={() => setDeleteChatDialog(false)}
                  className="min-w-20 rounded-lg border border-border bg-workspace px-4 py-2.5 text-sm font-medium"
                >
                  取消
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void deleteChat()}
                  className="min-w-28 rounded-lg bg-[#c83b2a] px-4 py-2.5 text-sm font-semibold text-white shadow-sm disabled:opacity-50"
                >
                  确认删除会话
                </button>
              </footer>
            </section>
          </div>
        )}
        {resetDialog && (
          <div
            className="fixed inset-0 z-50 grid place-items-center bg-foreground/20 p-4"
            role="presentation"
            onMouseDown={() => setResetDialog(false)}
          >
            <section
              role="dialog"
              aria-modal="true"
              aria-labelledby="reset-chat-title"
              className="w-full max-w-lg rounded-2xl border border-border bg-workspace p-5 shadow-xl"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <header>
                <p className="text-xs font-semibold text-destructive">
                  重置唯一会话
                </p>
                <h2
                  id="reset-chat-title"
                  className="mt-1 text-xl font-semibold"
                >
                  清空聊天记录与长期记忆
                </h2>
              </header>
              <p className="mt-3 text-sm text-muted-foreground">
                你可以同时修改最新的用户设定；确认后将无法恢复当前会话内容。
              </p>
              <label className="mt-4 block text-sm">
                用户设定
                <textarea
                  value={userSetting}
                  onChange={(event) => setUserSetting(event.target.value)}
                  rows={3}
                  className="mt-1 w-full rounded-lg border bg-surface px-3 py-2"
                />
              </label>
              <footer className="mt-5 flex justify-end gap-2 border-t border-border pt-4">
                <button
                  type="button"
                  onClick={() => setResetDialog(false)}
                  className="rounded-lg border px-4 py-2 text-sm"
                >
                  取消
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void reset()}
                  className="rounded-lg bg-destructive px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50"
                >
                  确认重置
                </button>
              </footer>
            </section>
          </div>
        )}
      </div>
    </section>
  );
}
