import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  ImagePlus,
  Pencil,
  MessageCircle,
  Plus,
  QrCode,
  Settings,
  Trash2,
  Bot,
} from "lucide-react";
import {
  kernelDelete,
  kernelGet,
  kernelPatch,
  kernelPost,
  kernelUpload,
  kernelUrl,
} from "./lib/kernel-api";
import { RoleChatWorkspace } from "./RoleChatWorkspace";

type Excerpt = {
  id: string;
  imageId: string;
  text: string;
  observedSpeakerName: string;
  occurredAt: string;
  confirmed: boolean;
};
type ImageItem = {
  id: string;
  originalName: string;
  recognitionStatus: string;
};
type MaterialSet = {
  id: string;
  name: string;
  selfSpeakerName?: string;
  speakerNames?: string[];
  images: ImageItem[];
  excerpts?: Excerpt[];
};
type StickerAsset = { id: string; category: string; originalName: string; imageUrl: string; mimeType: string; enabled: boolean };
type StickerCategory = { id: string; name: string; description: string; images: StickerAsset[] };
type Role = {
  id: string;
  name: string;
  isPreset: boolean;
  aliases: string[];
  personality: string;
  speechStyle: string;
  appearance: string;
  background: string;
  dialogueExamples: Array<{ text?: string; context?: string }>;
  materialDirty: boolean;
  materialSetIds: string[];
  materialMemory: string;
  materialUpdateStatus: "idle" | "queued" | "running" | "failed";
  materialUpdateError: string;
  stickerCategories: StickerCategory[];
};
type LibraryData = { work: { id: string }; sets: MaterialSet[]; roles: Role[] };
type MaterialChat = { id: string; userSetting: string; history: Array<{ role: "user" | "assistant"; content: string; status?: string }>; updatedAt?: string };
const failure = (value: unknown) =>
  value instanceof Error ? value.message : "请求失败";
const speakerBackground = (name: string) => {
  const hash = [...(name || "未命名")].reduce(
    (value, char) => (value * 31 + char.charCodeAt(0)) >>> 0,
    0,
  );
  return `hsl(${hash % 360} 72% 94%)`;
};

function Bubble({
  item,
  onSave,
  onDelete,
  source,
  selected,
  onToggle,
}: {
  item: Excerpt;
  onSave: (patch: Partial<Excerpt>) => void;
  onDelete: () => void;
  source: string;
  selected: boolean;
  onToggle: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [speakerDraft, setSpeakerDraft] = useState(item.observedSpeakerName);
  const [textDraft, setTextDraft] = useState(item.text);
  const commitEdits = () => {
    if (speakerDraft !== item.observedSpeakerName || textDraft !== item.text)
      onSave({ observedSpeakerName: speakerDraft, text: textDraft });
    setEditing(false);
  };
  return (
    <article onClick={() => { setSpeakerDraft(item.observedSpeakerName); setTextDraft(item.text); setEditing(true); }} className="flex cursor-text items-center gap-3 rounded-xl border px-3 py-2" style={{ backgroundColor: speakerBackground(item.observedSpeakerName) }}>
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <label title="选择此条用于创建角色卡" className="shrink-0 text-brand">
          <input type="checkbox" checked={selected} onChange={onToggle} />
        </label>
        {editing ? <div className="flex min-w-0 flex-1 items-center text-sm" onClick={(event) => event.stopPropagation()}><input autoFocus value={speakerDraft} onChange={(event) => setSpeakerDraft(event.target.value)} onBlur={commitEdits} onKeyDown={(event) => { if (event.key === "Enter") commitEdits(); if (event.key === "Escape") setEditing(false); }} placeholder="发言人" className="w-24 min-w-0 rounded bg-white/40 px-1 font-medium outline-none" /><span className="px-1 font-medium">:</span><input value={textDraft} onChange={(event) => setTextDraft(event.target.value)} onBlur={commitEdits} onKeyDown={(event) => { if (event.key === "Enter") commitEdits(); if (event.key === "Escape") setEditing(false); }} className="min-w-0 flex-1 rounded bg-white/40 px-1 outline-none" /></div> : <div className="flex min-w-0 flex-1 items-center gap-3 text-sm"><span className="shrink-0 rounded-md bg-white/55 px-2 py-0.5 font-medium">{item.observedSpeakerName || "未识别发言人"}</span><span className="min-w-0 truncate">{item.text}</span></div>}
        {!editing && <span className="max-w-44 shrink-0 truncate text-xs text-muted-foreground" title={source}>来源：{source}</span>}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <button type="button" title="删除此条" onClick={(event) => { event.stopPropagation(); onDelete(); }} className="text-destructive"><Trash2 className="size-4" /></button>
      </div>
    </article>
  );
}

export function RoleMaterialLibrary() {
  const nav = useNavigate(),
    uploadRef = useRef<HTMLInputElement>(null),
    sourceMenuRef = useRef<HTMLSpanElement>(null);
  const [data, setData] = useState<LibraryData | null>(null),
    [selectedSet, setSelectedSet] = useState<MaterialSet | null>(null),
    [selectedImage, setSelectedImage] = useState(""),
    [sourceMenuOpen, setSourceMenuOpen] = useState(false),
    [selectedRole, setSelectedRole] = useState(""),
    [chatRole, setChatRole] = useState<Role | null>(null),
    [chat, setChat] = useState<MaterialChat | null>(null),
    [chatInput, setChatInput] = useState(""),
    [roleMode, setRoleMode] = useState<"cards" | "chat">("cards"),
    [libraryTab, setLibraryTab] = useState<"materials" | "roles">("materials"),
    [createSetDialog, setCreateSetDialog] = useState(false),
    [renameSetTarget, setRenameSetTarget] = useState<MaterialSet | null>(null),
    [renameSetName, setRenameSetName] = useState(""),
    [createRoleDialog, setCreateRoleDialog] = useState(false),
    [editingRole, setEditingRole] = useState<Role | null>(null),
    [materialRole, setMaterialRole] = useState<Role | null>(null),
    [materialSetIds, setMaterialSetIds] = useState<string[]>([]),
    [newSet, setNewSet] = useState(""),
    [newRole, setNewRole] = useState(""),
    [newRoleAliases, setNewRoleAliases] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [recognizing, setRecognizing] = useState(false);
  const [stickerRole, setStickerRole] = useState<Role | null>(null),
    [stickerCategory, setStickerCategory] = useState("卖萌"),
    [newStickerCategory, setNewStickerCategory] = useState(""),
    [newStickerDescription, setNewStickerDescription] = useState(""),
    stickerUploadRef = useRef<HTMLInputElement>(null);
  const [selectedExcerptIds, setSelectedExcerptIds] = useState<string[]>([]);
  const load = async (preferred = "", preferredImage = "") => {
    const next = await kernelGet<LibraryData>("/api/role-material-library");
    setData(next);
    const id = preferred || selectedSet?.id || next.sets[0]?.id || "";
    if (id) {
      const full = await kernelGet<MaterialSet>(
        `/api/role-material-sets/${id}`,
      );
      setSelectedSet(full);
      setSelectedImage((current) => {
        const switchedSet = selectedSet?.id !== full.id;
        return preferredImage || (switchedSet ? full.images[0]?.id || "" : current || full.images[0]?.id || "");
      });
    } else setSelectedSet(null);
    setSelectedRole((current) => current || next.roles[0]?.id || "");
  };
  useEffect(() => {
    void load().catch((reason) => setError(failure(reason)));
  }, []);
  useEffect(() => {
    if (!sourceMenuOpen) return;
    const closeMenu = (event: MouseEvent) => {
      if (!sourceMenuRef.current?.contains(event.target as Node))
        setSourceMenuOpen(false);
    };
    document.addEventListener("mousedown", closeMenu);
    return () => document.removeEventListener("mousedown", closeMenu);
  }, [sourceMenuOpen]);
  const hasUpdatingRole = Boolean(data?.roles.some((item) => item.materialUpdateStatus === "queued" || item.materialUpdateStatus === "running"));
  useEffect(() => {
    if (!hasUpdatingRole) return;
    const timer = window.setInterval(() => void load(selectedSet?.id || "").catch((reason) => setError(failure(reason))), 1200);
    return () => window.clearInterval(timer);
  }, [hasUpdatingRole, selectedSet?.id]);
  useEffect(() => {
    if (roleMode !== "chat" || !chatRole || !data?.work.id) return;
    const timer = window.setInterval(() => {
      void kernelGet<MaterialChat>(`/api/works/${data.work.id}/roles/${chatRole.id}/chat`)
        .then((next) => setChat(next))
        .catch(() => { /* 会话可能尚未创建或刚被重置 */ });
    }, 1500);
    return () => window.clearInterval(timer);
  }, [roleMode, chatRole?.id, data?.work.id]);
  const role = data?.roles.find((item) => item.id === selectedRole);
  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (reason) {
      setError(failure(reason));
    } finally {
      setBusy(false);
    }
  };
  const updateStickerRole = (updater: (role: Role) => Role) => {
    setStickerRole((current) => current ? updater(current) : current);
    setData((current) => current ? { ...current, roles: current.roles.map((item) => item.id === stickerRole?.id ? updater(item) : item) } : current);
  };
  const uploadRoleStickers = (files: FileList | null, categoryName = stickerCategory) => run(async () => {
    if (!stickerRole || !files?.length) return;
    const uploaded: StickerAsset[] = [];
    for (const file of Array.from(files)) {
      const form = new FormData();
      form.append("category", categoryName);
      form.append("file", file);
      uploaded.push(await kernelUpload<StickerAsset>(`/api/role-material-roles/${stickerRole.id}/stickers`, form));
    }
    updateStickerRole((role) => {
      const categories = role.stickerCategories.map((item) => item.name === categoryName ? { ...item, images: [...item.images, ...uploaded] } : item);
      if (!categories.some((item) => item.name === categoryName)) categories.push({ id: categoryName, name: categoryName, description: "", images: uploaded });
      return { ...role, stickerCategories: categories };
    });
  });
  const createStickerCategory = () => run(async () => {
    if (!stickerRole || !newStickerCategory.trim()) return;
    const created = await kernelPost<StickerCategory>(`/api/role-material-roles/${stickerRole.id}/sticker-categories`, { name: newStickerCategory.trim(), description: newStickerDescription.trim() });
    updateStickerRole((role) => ({ ...role, stickerCategories: [...role.stickerCategories, created] }));
    setStickerCategory(created.name); setNewStickerCategory(""); setNewStickerDescription("");
  });
  const deleteRoleSticker = (asset: StickerAsset) => run(async () => {
    if (!stickerRole || !window.confirm(`删除表情包「${asset.originalName || asset.category}」？`)) return;
    await kernelDelete(`/api/role-material-roles/${stickerRole.id}/stickers/${asset.id}`);
    updateStickerRole((role) => ({ ...role, stickerCategories: role.stickerCategories.map((item) => ({ ...item, images: item.images.filter((image) => image.id !== asset.id) })) }));
  });
  const saveSelfSpeaker = (value: string) => run(async () => {
    if (!selectedSet) return;
    await kernelPatch<MaterialSet>(`/api/role-material-sets/${selectedSet.id}`, { name: selectedSet.name, self_speaker_name: value });
    await load(selectedSet.id, selectedImage);
  });
  const openRoleChat = (item: Role) => run(async () => {
    if (!data) return;
    setChatRole(item);
    setChatInput("");
    try {
      setChat(await kernelGet<MaterialChat>(`/api/works/${data.work.id}/roles/${item.id}/chat`));
    } catch {
      setChat(await kernelPost<MaterialChat>(`/api/works/${data.work.id}/roles/${item.id}/chat`, { user_setting: "" }));
    }
  });
  const enterChatMode = () => {
    const target = data?.roles.find((item) => item.id === selectedRole) || data?.roles[0];
    if (!target) return;
    setRoleMode("chat");
    void openRoleChat(target);
  };
  const openRoleChatFromCard = (item: Role) => {
    setSelectedRole(item.id);
    setRoleMode("chat");
    void openRoleChat(item);
  };
  const leaveChatMode = () => {
    setRoleMode("cards");
    setChatRole(null);
    setChat(null);
  };
  const sendRoleChat = () => run(async () => {
    if (!data || !chatRole || !chat || !chatInput.trim()) return;
    const message = chatInput.trim();
    setChatInput("");
    setChat((current) => current ? { ...current, history: [...current.history, { role: "user", content: message }, { role: "assistant", content: "", status: "generating" }] } : current);
    let polling = true;
    const poll = async () => {
      while (polling) {
        await new Promise<void>((resolve) => window.setTimeout(resolve, 280));
        if (!polling) break;
        try { setChat(await kernelGet<MaterialChat>(`/api/works/${data.work.id}/roles/${chatRole.id}/chat`)); } catch { /* 主请求返回最终错误 */ }
      }
    };
    void poll();
    try { setChat(await kernelPost<MaterialChat>(`/api/works/${data.work.id}/roles/${chatRole.id}/chat/turn`, { message })); }
    catch (reason) { setChat((current) => current ? { ...current, history: current.history.slice(0, -2) } : current); setChatInput(message); throw reason; }
    finally { polling = false; }
  });
  const createSet = () =>
    run(async () => {
      if (!newSet.trim()) {
        setError("请填写素材集名称。");
        return;
      }
      const set = await kernelPost<MaterialSet>("/api/role-material-sets", {
        name: newSet.trim(),
      });
      setNewSet("");
      setCreateSetDialog(false);
      await load(set.id);
    });
  const deleteSet = (targetSet?: MaterialSet) =>
    run(async () => {
      const target = targetSet || selectedSet;
      if (
        !target ||
        !window.confirm(
          `删除素材集「${target.name}」及其中的识别对话？已保存角色卡会保留。`,
        )
      )
        return;
      await kernelDelete(`/api/role-material-sets/${target.id}`);
      const deletingSelected = selectedSet?.id === target.id;
      if (deletingSelected) setSelectedImage("");
      await load(deletingSelected ? "" : selectedSet?.id || "");
    });
  const renameSet = () =>
    run(async () => {
      if (!renameSetTarget || !renameSetName.trim()) {
        setError("请填写素材集名称。");
        return;
      }
      if (renameSetName.trim() === renameSetTarget.name) {
        setRenameSetTarget(null);
        return;
      }
      await kernelPatch<MaterialSet>(`/api/role-material-sets/${renameSetTarget.id}`, { name: renameSetName.trim() });
      const targetId = renameSetTarget.id;
      setRenameSetTarget(null);
      await load(targetId, selectedSet?.id === targetId ? selectedImage : "");
    });
  const upload = (files: FileList | null) =>
    run(async () => {
      if (!selectedSet || !files?.length) return;
      if (!window.confirm("将把所选聊天截图发送至阿里云百炼的 Qwen3-VL（qwen3-vl-plus）识别。原始图片仅在本次识别中使用，不会保存到素材库；识别后只保留可编辑的对话文本。是否继续？")) return;
      setRecognizing(true);
      try {
        let latestImageId = "";
        for (const file of Array.from(files)) {
          const form = new FormData();
          form.append("file", file);
          const updated = await kernelUpload<MaterialSet>(
            `/api/role-material-sets/${selectedSet.id}/images`,
            form,
          );
          latestImageId = updated.images.at(-1)?.id || latestImageId;
        }
        await load(selectedSet.id, latestImageId);
      } finally {
        setRecognizing(false);
      }
    });
  const reorder = (direction: number) =>
    run(async () => {
      if (!selectedSet || !selectedImage) return;
      const ids = selectedSet.images.map((item) => item.id),
        index = ids.indexOf(selectedImage),
        target = index + direction;
      if (index < 0 || target < 0 || target >= ids.length) return;
      [ids[index], ids[target]] = [ids[target], ids[index]];
      await kernelPatch(
        `/api/role-material-sets/${selectedSet.id}/images/reorder`,
        { image_ids: ids },
      );
      await load(selectedSet.id);
    });
  const saveExcerpt = (item: Excerpt, patch: Partial<Excerpt>) =>
    run(async () => {
      const changed = await kernelPatch<Excerpt>(
        `/api/role-material-excerpts/${item.id}`,
        {
          text: patch.text ?? item.text,
          observed_speaker_name:
            patch.observedSpeakerName ?? item.observedSpeakerName,
          occurred_at: patch.occurredAt ?? item.occurredAt,
          confirmed: patch.confirmed ?? item.confirmed,
        },
      );
      setSelectedSet((current) =>
        current
          ? {
              ...current,
              excerpts: (current.excerpts || []).map((row) =>
                row.id === changed.id ? changed : row,
              ),
            }
          : current,
      );
    });
  const deleteExcerpt = (item: Excerpt) =>
    run(async () => {
      if (!window.confirm("删除这条识别气泡？")) return;
      await kernelDelete(`/api/role-material-excerpts/${item.id}`);
      setSelectedSet((current) =>
        current
          ? {
              ...current,
              excerpts: (current.excerpts || []).filter(
                (row) => row.id !== item.id,
              ),
            }
          : current,
      );
    });
  const deleteSelectedExcerpts = () =>
    run(async () => {
      if (!selectedExcerptIds.length) return;
      if (!window.confirm(`删除已勾选的 ${selectedExcerptIds.length} 条消息？已保存的人物卡不会被删除。`)) return;
      const ids = [...selectedExcerptIds];
      await Promise.all(ids.map((id) => kernelDelete(`/api/role-material-excerpts/${id}`)));
      setSelectedSet((current) =>
        current
          ? { ...current, excerpts: (current.excerpts || []).filter((item) => !ids.includes(item.id)) }
          : current,
      );
      setSelectedExcerptIds([]);
    });
  const createRole = (nameOverride = "") =>
    run(async () => {
      const name = (nameOverride || newRole).trim();
      if (!name) throw new Error("请填写角色名称");
      const created = await kernelPost<Role>("/api/role-material-roles", {
        name,
        aliases: newRoleAliases.split(/[，,、]/).map((item) => item.trim()).filter(Boolean),
        excerpt_ids: [],
      });
      setNewRole("");
      setNewRoleAliases("");
      setCreateRoleDialog(false);
      setSelectedRole(created.id);
      setSelectedExcerptIds([]);
      await load(selectedSet?.id);
      setLibraryTab("roles");
    });
  const saveRoleEdit = () =>
    run(async () => {
      if (!editingRole || !data) return;
      if (!editingRole.name.trim()) throw new Error("请填写角色名称");
      await kernelPatch(`/api/works/${data.work.id}/roles/${editingRole.id}`, {
        name: editingRole.name.trim(),
        aliases: editingRole.aliases,
        identity: "",
        personality: editingRole.personality,
        speech_style: editingRole.speechStyle,
        appearance: editingRole.appearance,
        background: editingRole.background,
        memory_chapter: 0,
        dialogue_examples: editingRole.dialogueExamples || [],
      });
      setEditingRole(null);
      await load(selectedSet?.id || "");
    });
  const saveMaterialSets = () =>
    run(async () => {
      if (!materialRole) return;
      await kernelPatch(`/api/role-material-roles/${materialRole.id}/sets`, { set_ids: materialSetIds });
      setMaterialRole(null);
      await load(selectedSet?.id || "");
    });
  const refreshRole = (target: Role) =>
    run(async () => {
      const updated = await kernelPost<Role>(`/api/role-material-roles/${target.id}/refresh`, {});
      setData((current) => current ? { ...current, roles: current.roles.map((item) => item.id === updated.id ? updated : item) } : current);
    });
  const deleteRole = () =>
    run(async () => {
      if (
        !role ||
        !data ||
        !window.confirm(
          `删除角色卡「${role.name}」及其唯一会话？素材图片和气泡会保留。`,
        )
      )
        return;
      await kernelDelete(`/api/works/${data.work.id}/roles/${role.id}`);
      setSelectedRole("");
      await load(selectedSet?.id);
    });
  const excerpts = (selectedSet?.excerpts || []).filter(
    (item) => !selectedImage || item.imageId === selectedImage,
  );
  const compactChat = libraryTab === "roles" && roleMode === "chat";
  if (compactChat && data) {
    return (
      <RoleChatWorkspace
        workId={data.work.id}
        onBack={leaveChatMode}
        initialContactId={
          chatRole
            ? `material:${chatRole.id}`
            : selectedRole
              ? `material:${selectedRole}`
              : undefined
        }
      />
    );
  }
  return (
    <main className={`min-h-screen bg-background ${compactChat ? "p-0" : "p-5 md:p-8"}`}>
      <div className={compactChat ? "h-dvh" : "mx-auto max-w-7xl"}>
        {!compactChat && <div className="flex items-center justify-between gap-4">
          <button
            onClick={() => nav("/")}
            className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="size-4" />
            返回作品库
          </button>
          <div className="flex items-center gap-1">
            <button type="button" title="加入讨论群" aria-label="加入讨论群" onClick={() => window.dispatchEvent(new Event("story:open-community-qr"))} className="rounded-lg p-2 hover:bg-hover"><QrCode className="size-4" /></button>
            <button type="button" title="微信接入" aria-label="微信接入" onClick={() => nav("/wechat")} className="rounded-lg p-2 hover:bg-hover"><Bot className="size-4" /></button>
            <button type="button" title="设置" aria-label="设置" onClick={() => nav("/settings")} className="rounded-lg p-2 hover:bg-hover"><Settings className="size-4" /></button>
          </div>
        </div>}
        {!compactChat && <header className="mt-5 flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold text-brand">
              PRIVATE MATERIALS
            </p>
            <h1 className="mt-1 text-2xl font-semibold">角色素材库</h1>
            <p className="mt-2 text-sm text-muted-foreground">
              上传截图，逐条确认对话，再生成可编辑的人物卡。图片与原文只用于你本机配置的识别服务。
            </p>
          </div>
          <div>
            <button
              type="button"
              onClick={() => { setNewSet(""); setError(""); setCreateSetDialog(true); }}
              className="inline-flex items-center gap-1 rounded-lg bg-foreground px-3 py-2 text-sm text-primary-foreground"
            >
              <Plus className="size-4" />
              新建素材集
            </button>
          </div>
        </header>}
        {error && (
          <p className="mt-4 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-sm text-destructive">
            {error}
          </p>
        )}
        {!compactChat && <nav aria-label="角色素材库内容" role="tablist" className="mt-6 flex w-fit rounded-lg border bg-workspace p-1">
          {[["materials", "素材管理"], ["roles", "角色卡"]].map(([key, label]) => (
            <button key={key} type="button" role="tab" aria-selected={libraryTab === key} onClick={() => setLibraryTab(key as "materials" | "roles")} className={`rounded-md border px-3 py-1.5 text-sm transition-colors ${libraryTab === key ? "border-brand-border bg-brand-soft font-semibold text-brand" : "border-transparent hover:bg-hover"}`}>
              {label}
            </button>
          ))}
        </nav>}
        {createSetDialog && <div className="fixed inset-0 z-[70] grid place-items-center bg-black/40 p-4"><form onSubmit={(event) => { event.preventDefault(); void createSet(); }} className="w-full max-w-md rounded-[22px] border bg-workspace p-6 shadow-[var(--shadow-floating-strong)]"><h2 className="text-xl font-semibold">新建素材集</h2><p className="mt-2 text-sm text-muted-foreground">一个素材集可放入多张连续聊天截图，再逐条确认与标注。</p><label className="mt-5 block text-sm">素材集名称<input autoFocus value={newSet} onChange={(event) => setNewSet(event.target.value)} placeholder="例如：与小明的聊天" className="mt-1 w-full rounded-lg border bg-surface px-3 py-2" /></label><div className="mt-6 flex justify-end gap-2"><button type="button" onClick={() => setCreateSetDialog(false)} className="rounded-lg border px-4 py-2 text-sm">取消</button><button disabled={busy || !newSet.trim()} className="rounded-lg bg-foreground px-4 py-2 text-sm text-primary-foreground disabled:opacity-50">{busy ? "创建中…" : "创建素材集"}</button></div></form></div>}
        {renameSetTarget && <div className="fixed inset-0 z-[70] grid place-items-center bg-black/40 p-4"><form onSubmit={(event) => { event.preventDefault(); void renameSet(); }} className="w-full max-w-md rounded-[22px] border bg-workspace p-6 shadow-[var(--shadow-floating-strong)]"><h2 className="text-xl font-semibold">修改素材集名称</h2><label className="mt-5 block text-sm">素材集名称<input autoFocus value={renameSetName} onChange={(event) => setRenameSetName(event.target.value)} className="mt-1 w-full rounded-lg border bg-surface px-3 py-2" /></label><div className="mt-6 flex justify-end gap-2"><button type="button" onClick={() => setRenameSetTarget(null)} className="rounded-lg border px-4 py-2 text-sm">取消</button><button disabled={busy || !renameSetName.trim()} className="rounded-lg bg-foreground px-4 py-2 text-sm text-primary-foreground disabled:opacity-50">{busy ? "保存中…" : "保存名称"}</button></div></form></div>}
        {createRoleDialog && <div className="fixed inset-0 z-[70] grid place-items-center bg-black/40 p-4"><form onSubmit={(event) => { event.preventDefault(); void createRole(); }} className="w-full max-w-md rounded-[22px] border bg-workspace p-6 shadow-[var(--shadow-floating-strong)]"><h2 className="text-xl font-semibold">新建角色卡</h2><p className="mt-2 text-sm text-muted-foreground">创建后可在角色卡中关联已有素材集，再更新角色信息。</p><label className="mt-5 block text-sm">角色名称<input autoFocus value={newRole} onChange={(event) => setNewRole(event.target.value)} placeholder="例如：林晚" className="mt-1 w-full rounded-lg border bg-surface px-3 py-2" /></label><label className="mt-3 block text-sm">别名<input value={newRoleAliases} onChange={(event) => setNewRoleAliases(event.target.value)} placeholder="多个别名用逗号分隔" className="mt-1 w-full rounded-lg border bg-surface px-3 py-2" /></label><div className="mt-6 flex justify-end gap-2"><button type="button" onClick={() => setCreateRoleDialog(false)} className="rounded-lg border px-4 py-2 text-sm">取消</button><button disabled={busy || !newRole.trim()} className="rounded-lg bg-brand px-3 py-2 text-sm font-medium text-white disabled:opacity-50">{busy ? "创建中…" : "创建角色卡"}</button></div></form></div>}
        {editingRole && <div className="fixed inset-0 z-[70] grid place-items-center bg-black/40 p-4"><section className="max-h-[88vh] w-full max-w-2xl overflow-auto rounded-[22px] border bg-workspace p-6 shadow-[var(--shadow-floating-strong)]"><div className="flex items-center justify-between gap-4"><div><h2 className="text-xl font-semibold">编辑角色</h2><p className="mt-1 text-sm text-muted-foreground">查看并修改当前已抽取的人物卡信息。</p></div><button type="button" onClick={() => setEditingRole(null)} className="rounded-lg border px-3 py-1.5 text-sm">取消</button></div><label className="mt-5 block text-sm">名称<input autoFocus value={editingRole.name} onChange={(event) => setEditingRole((current) => current ? { ...current, name: event.target.value } : current)} className="mt-1 w-full rounded-lg border bg-surface px-3 py-2" /></label><label className="mt-3 block text-sm">别名<input value={editingRole.aliases.join("、")} onChange={(event) => setEditingRole((current) => current ? { ...current, aliases: event.target.value.split(/[，,、]/).map((item) => item.trim()).filter(Boolean) } : current)} placeholder="用逗号分隔" className="mt-1 w-full rounded-lg border bg-surface px-3 py-2" /></label>{([['background','背景'],['personality','性格'],['speechStyle','表达风格']] as const).map(([key,label]) => <label key={key} className="mt-3 block text-sm">{label}<textarea value={editingRole[key] || ""} onChange={(event) => setEditingRole((current) => current ? { ...current, [key]: event.target.value } : current)} className="mt-1 w-full rounded-lg border bg-surface p-3 text-sm" rows={3} /></label>)}<label className="mt-3 block text-sm">长期记忆<textarea readOnly value={editingRole.materialMemory || ""} placeholder="更新角色后会在这里展示从素材中提炼的长期记忆。" className="mt-1 w-full rounded-lg border bg-surface p-3 text-sm text-muted-foreground" rows={3} /></label><div className="mt-6 flex justify-end"><button type="button" disabled={busy} onClick={() => void saveRoleEdit()} className="rounded-lg bg-brand px-4 py-2 text-sm font-medium text-white disabled:opacity-50">保存修改</button></div></section></div>}
        {materialRole && <div className="fixed inset-0 z-[70] grid place-items-center bg-black/40 p-4"><section className="w-full max-w-md rounded-[22px] border bg-workspace p-6 shadow-[var(--shadow-floating-strong)]"><h2 className="text-xl font-semibold">关联素材集</h2><p className="mt-2 text-sm text-muted-foreground">选择「{materialRole.name}」可使用的已有素材集。取消勾选只会解除关联，不会删除素材集。</p><div className="mt-5 max-h-72 space-y-2 overflow-auto">{data?.sets.map((item) => <label key={item.id} className="flex items-center gap-2 rounded-lg border bg-surface px-3 py-2 text-sm"><input type="checkbox" checked={materialSetIds.includes(item.id)} onChange={() => setMaterialSetIds((current) => current.includes(item.id) ? current.filter((id) => id !== item.id) : [...current, item.id])} /><span className="truncate">{item.name}</span></label>)}{!data?.sets.length && <p className="py-6 text-center text-sm text-muted-foreground">暂无素材集，请先在素材管理中创建。</p>}</div><div className="mt-6 flex justify-end gap-2"><button type="button" onClick={() => setMaterialRole(null)} className="rounded-lg border px-4 py-2 text-sm">取消</button><button type="button" disabled={busy} onClick={() => void saveMaterialSets()} className="rounded-lg bg-brand px-4 py-2 text-sm font-medium text-white disabled:opacity-50">保存关联</button></div></section></div>}
        {stickerRole && <div className="fixed inset-0 z-[70] grid place-items-center bg-black/40 p-4"><section className="max-h-[88vh] w-full max-w-3xl overflow-auto rounded-[22px] border bg-workspace p-6 shadow-[var(--shadow-floating-strong)]"><div className="flex items-center justify-between gap-4"><div><h2 className="text-xl font-semibold">管理「{stickerRole.name}」表情包</h2><p className="mt-1 text-sm text-muted-foreground">每个分类支持多张图片，聊天时会从对应分类随机选择。</p></div><button type="button" onClick={() => setStickerRole(null)} className="rounded-lg border px-3 py-1.5 text-sm">关闭</button></div><div className="mt-5 rounded-xl border bg-surface p-3"><p className="text-sm font-medium">创建自定义分类</p><div className="mt-2 flex flex-wrap gap-2"><input value={newStickerCategory} onChange={(event) => setNewStickerCategory(event.target.value)} placeholder="分类名" className="min-w-32 flex-1 rounded-lg border bg-workspace px-3 py-2 text-sm" /><input value={newStickerDescription} onChange={(event) => setNewStickerDescription(event.target.value)} placeholder="分类描述（可选）" className="min-w-48 flex-[2] rounded-lg border bg-workspace px-3 py-2 text-sm" /><button type="button" disabled={busy || !newStickerCategory.trim()} onClick={() => void createStickerCategory()} className="rounded-lg border border-brand-border px-3 py-2 text-sm text-brand disabled:opacity-50">创建分类</button></div></div><input ref={stickerUploadRef} type="file" accept="image/jpeg,image/png,image/webp,image/gif" multiple className="hidden" onChange={(event) => { void uploadRoleStickers(event.target.files); event.currentTarget.value = ""; }} /><div className="mt-5 space-y-5">{stickerRole.stickerCategories.map((category) => <section key={category.id}><div className="flex items-center justify-between"><div><h3 className="font-medium">{category.name}</h3><p className="text-xs text-muted-foreground">{category.description || "自定义表情包分类"}</p></div><div className="flex items-center gap-2"><span className="text-xs text-muted-foreground">{category.images.length} 张{category.images.length === 0 ? "（不会发送）" : ""}</span><button type="button" title={`上传到${category.name}`} aria-label={`上传到${category.name}`} disabled={busy} onClick={() => { setStickerCategory(category.name); stickerUploadRef.current?.click(); }} className="rounded-md p-1.5 text-brand hover:bg-brand-soft disabled:opacity-50"><ImagePlus className="size-4" /></button></div></div><div className="mt-2 grid grid-cols-3 gap-3 sm:grid-cols-5">{category.images.map((asset) => <div key={asset.id} className="group relative rounded-lg border bg-surface p-2"><img src={kernelUrl(asset.imageUrl)} alt={asset.originalName || category.name} className="aspect-square w-full rounded object-contain" /><button type="button" title="删除表情包" aria-label={`删除${asset.originalName || category.name}`} onClick={() => void deleteRoleSticker(asset)} className="absolute right-1 top-1 rounded-md bg-white/90 p-1 text-destructive opacity-0 shadow-sm transition-opacity group-hover:opacity-100"><Trash2 className="size-3.5" /></button></div>)}</div></section>)}{!stickerRole.stickerCategories.length && <p className="py-12 text-center text-sm text-muted-foreground">还没有表情包，请先创建分类。</p>}</div></section></div>}
        {libraryTab === "materials" && !data?.sets.length ? (
          <section className="mt-4 rounded-2xl border border-dashed bg-workspace px-6 py-16 text-center">
            <ImagePlus className="mx-auto size-8 text-brand" />
            <h2 className="mt-4 text-lg font-semibold">先创建一个素材集</h2>
            <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-muted-foreground">上传图片，将识别出的文字和人物信息整理成素材集。你可以核对内容、标注人物，用于生成人物卡。</p>
            <button type="button" onClick={() => setCreateSetDialog(true)} className="mt-5 inline-flex items-center gap-1 rounded-lg bg-foreground px-4 py-2 text-sm text-primary-foreground"><Plus className="size-4" />新建素材集</button>
          </section>
        ) : <div className={`grid gap-4 ${compactChat ? "h-full grid-cols-1" : `mt-4 ${libraryTab === "materials" ? "lg:grid-cols-[220px_minmax(0,1fr)]" : "grid-cols-1"}`}`}>
          {libraryTab === "materials" && <>
          <aside className="rounded-2xl border bg-workspace p-3">
            <p className="px-2 text-xs font-medium text-muted-foreground">素材集</p>
            <div className="mt-2 space-y-1">
              {data?.sets.map((item) => (
                <div
                  key={item.id}
                  className={`flex w-full items-center gap-2 rounded-xl px-3 py-2 text-sm ${selectedSet?.id === item.id ? "bg-brand-soft text-brand" : "hover:bg-hover"}`}
                >
                  <button type="button" onClick={() => void load(item.id)} className="min-w-0 flex-1 text-left">
                    <span className="block truncate font-medium">{item.name}</span>
                    <span className="text-xs text-muted-foreground">{item.images.length} 次识别</span>
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => { setRenameSetName(item.name); setRenameSetTarget(item); setError(""); }}
                    title={`修改素材集名称「${item.name}」`}
                    aria-label={`修改素材集名称「${item.name}」`}
                    className="shrink-0 rounded-md p-1.5 text-muted-foreground hover:bg-hover hover:text-brand disabled:opacity-40"
                  >
                    <Pencil className="size-4" />
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void deleteSet(item)}
                    title={`删除素材集「${item.name}」`}
                    aria-label={`删除素材集「${item.name}」`}
                    className="shrink-0 rounded-md p-1.5 text-muted-foreground hover:bg-destructive/10 hover:text-destructive disabled:opacity-40"
                  >
                    <Trash2 className="size-4" />
                  </button>
                </div>
              ))}
            </div>
          </aside>
          <section className="min-w-0 rounded-2xl border bg-workspace p-4">
            {selectedSet ? (
              <>
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-xs text-brand">{selectedSet.name}</p>
                    <div className="mt-1 flex flex-wrap items-center gap-3">
                      <h2 className="text-lg font-semibold">已提取的可编辑对话</h2>
                      <label className="flex items-center gap-2 text-sm text-muted-foreground">
                        <span className="shrink-0">来源</span>
                        <span ref={sourceMenuRef} className="relative inline-flex max-w-56">
                          <button
                            type="button"
                            aria-haspopup="listbox"
                            aria-expanded={sourceMenuOpen}
                            onClick={() => setSourceMenuOpen((open) => !open)}
                            className="inline-flex min-w-40 items-center justify-between gap-3 rounded-lg border border-border bg-workspace px-3 py-1.5 text-sm text-foreground outline-none hover:bg-hover focus:border-brand focus:ring-2 focus:ring-brand/20"
                          >
                            <span className="truncate">{selectedSet.images.find((image) => image.id === selectedImage)?.originalName || "全部图片"}</span>
                            <ChevronDown className={`size-4 shrink-0 text-muted-foreground transition-transform ${sourceMenuOpen ? "rotate-180" : ""}`} />
                          </button>
                          {sourceMenuOpen && <div role="listbox" className="absolute left-0 top-full z-30 mt-1 max-h-60 min-w-full overflow-auto rounded-lg border border-border bg-workspace p-1 text-sm shadow-[var(--shadow-floating)]">
                            <button type="button" role="option" aria-selected={!selectedImage} onClick={() => { setSelectedImage(""); setSourceMenuOpen(false); }} className={`block w-full rounded-md px-3 py-2 text-left ${!selectedImage ? "bg-brand-soft text-brand" : "hover:bg-hover"}`}>全部图片</button>
                            {selectedSet.images.map((image) => <button key={image.id} type="button" role="option" aria-selected={selectedImage === image.id} onClick={() => { setSelectedImage(image.id); setSourceMenuOpen(false); }} className={`block w-full truncate rounded-md px-3 py-2 text-left ${selectedImage === image.id ? "bg-brand-soft text-brand" : "hover:bg-hover"}`}>{image.originalName || "识别截图"}</button>)}
                          </div>}
                        </span>
                      </label>
                      <label className="flex items-center gap-2 text-sm text-muted-foreground">
                        <span className="shrink-0">本人发言人</span>
                        <select
                          value={selectedSet.selfSpeakerName || ""}
                          onChange={(event) => void saveSelfSpeaker(event.target.value)}
                          disabled={busy}
                          className="min-w-32 rounded-lg border border-border bg-workspace px-3 py-1.5 text-sm text-foreground outline-none hover:bg-hover focus:border-brand focus:ring-2 focus:ring-brand/20"
                        >
                          <option value="">未标注</option>
                          {(selectedSet.speakerNames || []).map((name) => <option key={name} value={name}>{name}</option>)}
                        </select>
                      </label>
                    </div>
                  </div>
                  <div>
                    <input
                      ref={uploadRef}
                      type="file"
                      accept="image/png,image/jpeg,image/webp"
                      multiple
                      className="hidden"
                      onChange={(e) => void upload(e.target.files)}
                    />
                    {recognizing && <span className="mr-3 inline-flex items-center gap-2 text-xs text-brand"><span className="size-3 animate-spin rounded-full border-2 border-brand/30 border-t-brand" />正在识别图片，请稍候…</span>}
                    <button
                      disabled={busy}
                      onClick={() => uploadRef.current?.click()}
                      className="inline-flex items-center gap-1 rounded-lg border px-3 py-2 text-sm"
                    >
                      <ImagePlus className="size-4" />
                      {recognizing ? "识别中…" : "上传并识别截图"}
                    </button>
                  </div>
                </div>
                <div className="mt-3 space-y-3">
                  {excerpts.length > 0 && <div className="flex items-center justify-between gap-3 border-b pb-2">
                    <p className="text-xs text-muted-foreground">已选择 {selectedExcerptIds.filter((id) => excerpts.some((item) => item.id === id)).length} 条本页对话</p>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => {
                        const pageIds = excerpts.map((item) => item.id);
                        const pageSelected = pageIds.every((id) => selectedExcerptIds.includes(id));
                        setSelectedExcerptIds((current) => pageSelected ? current.filter((id) => !pageIds.includes(id)) : [...new Set([...current, ...pageIds])]);
                        }}
                        className="rounded-lg border border-brand-border px-3 py-1.5 text-xs text-brand hover:bg-brand-soft"
                      >
                        {excerpts.every((item) => selectedExcerptIds.includes(item.id)) ? "取消全选本页" : "全选本页"}
                      </button>
                      <button
                        type="button"
                        disabled={selectedExcerptIds.length === 0 || busy}
                        onClick={() => void deleteSelectedExcerpts()}
                        className="inline-flex items-center gap-1 rounded-lg border border-destructive/30 px-3 py-1.5 text-xs text-destructive hover:bg-destructive/5 disabled:opacity-50"
                      >
                        <Trash2 className="size-3.5" />
                        删除已选
                      </button>
                    </div>
                  </div>}
                  {excerpts.length === 0 ? (
                    <p className="rounded-xl border border-dashed px-4 py-10 text-center text-sm text-muted-foreground">
                      上传截图后会立即识别；原图不会保存，识别结果会在这里按聊天气泡展示。
                    </p>
                  ) : (
                    excerpts.map((item) => (
                      <Bubble
                        key={item.id}
                        item={item}
                        source={selectedSet.images.find((image) => image.id === item.imageId)?.originalName || "识别截图"}
                        onSave={(patch) => void saveExcerpt(item, patch)}
                        onDelete={() => void deleteExcerpt(item)}
                        selected={selectedExcerptIds.includes(item.id)}
                        onToggle={() =>
                          setSelectedExcerptIds((current) =>
                            current.includes(item.id)
                              ? current.filter((id) => id !== item.id)
                              : [...current, item.id],
                          )
                        }
                      />
                    ))
                  )}
                </div>
                {selectedImage && (
                  <div className="mt-4 flex flex-wrap justify-end gap-2 border-t pt-3">
                    <button
                      disabled={busy}
                      onClick={() => void reorder(-1)}
                      className="rounded-lg border p-2"
                      title="上一张图片"
                      aria-label="上一张图片"
                    >
                      <ChevronLeft className="size-4" />
                    </button>
                    <button
                      disabled={busy}
                      onClick={() => void reorder(1)}
                      className="rounded-lg border p-2"
                      title="下一张图片"
                      aria-label="下一张图片"
                    >
                      <ChevronRight className="size-4" />
                    </button>
                  </div>
                )}
              </>
            ) : (
              <p className="py-20 text-center text-sm text-muted-foreground">
                先新建一个素材集，开始整理截图。
              </p>
            )}
          </section>
          </>}
          {libraryTab === "roles" && <aside className={compactChat ? "h-full" : "space-y-4"}>
            {roleMode === "chat" && chatRole && chat ? <div className="grid h-full overflow-hidden bg-[#e7e8eb] md:grid-cols-[300px_minmax(0,1fr)]">
              <aside className="hidden border-r border-black/5 p-3 md:block"><div className="mb-3 rounded-lg bg-white/80 px-3 py-2 text-xs text-muted-foreground">角色会话</div><div className="space-y-1">{data?.roles.map((item) => <button key={item.id} type="button" onClick={() => void openRoleChat(item)} className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left ${item.id === chatRole.id ? "bg-[#09b96b] text-white" : "hover:bg-white/70"}`}><span className="grid size-8 shrink-0 place-items-center rounded-md bg-brand-soft text-xs font-semibold text-brand">{item.name.slice(0, 1)}</span><span className="min-w-0 truncate text-sm">{item.name}</span></button>)}</div></aside>
              <section className="flex min-w-0 flex-col overflow-hidden bg-[#f0f2f5]">
              <header className="flex items-center justify-between border-b bg-[#f7f7f7] px-5 py-3"><div className="flex items-center gap-3"><span className="grid size-10 place-items-center rounded-md bg-brand-soft text-lg font-semibold text-brand">{chatRole.name.slice(0, 1)}</span><div><p className="font-semibold">{chatRole.name}</p><p className="text-xs text-muted-foreground">在线 · 唯一会话</p></div></div><button type="button" onClick={leaveChatMode} className="inline-flex items-center gap-1 rounded-lg border bg-white px-3 py-1.5 text-sm"><ArrowLeft className="size-4" />角色卡</button></header>
              <div className="min-h-0 flex-1 space-y-4 overflow-auto bg-[radial-gradient(#d9d9d9_0.7px,transparent_0.7px)] bg-[size:14px_14px] px-5 py-5">{chat.history.map((item, index) => <div key={`${index}-${item.role}`} className={`flex items-end gap-2 ${item.role === "user" ? "justify-end" : "justify-start"}`}>{item.role !== "user" && <span className="grid size-8 shrink-0 place-items-center rounded-md bg-brand-soft text-xs font-semibold text-brand">{chatRole.name.slice(0, 1)}</span>}<div className={`max-w-[75%] whitespace-pre-wrap rounded-xl px-3.5 py-2.5 text-sm leading-6 shadow-sm ${item.role === "user" ? "rounded-br-sm bg-[#95ec69] text-[#17300f]" : "rounded-bl-sm bg-white text-[#252525]"}`}>{item.content || (item.status === "generating" ? "正在回复…" : "")}</div>{item.role === "user" && <span className="grid size-8 shrink-0 place-items-center rounded-md bg-[#d7e8c5] text-xs text-[#4b6940]">我</span>}</div>)}</div>
              <form onSubmit={(event) => { event.preventDefault(); void sendRoleChat(); }} className="flex gap-2 border-t bg-[#f7f7f7] p-4"><input value={chatInput} onChange={(event) => setChatInput(event.target.value)} placeholder={`发消息给 ${chatRole.name}`} className="min-w-0 flex-1 rounded-lg border-0 bg-white px-4 py-3 text-sm shadow-sm outline-none" /><button disabled={busy || !chatInput.trim()} className="rounded-lg bg-[#07c160] p-3 text-white disabled:opacity-40"><MessageCircle className="size-4" /></button></form>
              </section>
            </div> : <section className="rounded-2xl border bg-workspace p-4">
              <div className="flex items-center justify-between"><div><p className="text-xs font-medium text-brand">角色</p><h2 className="mt-1 font-semibold">人物卡</h2></div><div className="flex items-center gap-2"><button type="button" disabled={busy || !data?.roles.length} onClick={enterChatMode} className="inline-flex items-center gap-1 rounded-lg border border-brand-border bg-brand-soft px-3 py-2 text-sm font-medium text-brand disabled:opacity-50"><MessageCircle className="size-4" />聊天</button><button type="button" disabled={busy} onClick={() => { setNewRole(""); setError(""); setCreateRoleDialog(true); }} className="inline-flex items-center gap-1 rounded-lg bg-brand px-3 py-2 text-sm font-medium text-white disabled:opacity-50"><Plus className="size-4" />新建</button></div></div>
              {!data?.roles.length ? <p className="py-12 text-center text-sm text-muted-foreground">还没有角色卡，点击右上角“新建”。</p> : <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{data.roles.map((item) => <article key={item.id} className={`rounded-xl border p-3 ${selectedRole === item.id ? "border-brand-border bg-brand-soft" : "bg-surface"}`}><button type="button" onClick={() => setSelectedRole(item.id)} className="w-full text-left"><div className="flex items-center gap-2"><p className="truncate font-medium">{item.name}</p>{item.isPreset && <span className="shrink-0 rounded-full bg-brand-soft px-2 py-0.5 text-[10px] font-medium text-brand">预置</span>}</div><p className="mt-1 truncate text-xs text-muted-foreground">别名：{item.aliases.length ? item.aliases.join("、") : "未设置"}</p><p className="mt-1 text-xs text-muted-foreground">{item.isPreset ? "系统角色，不可修改或关联素材集" : "角色卡素材已关联后可更新"}</p></button><div className="mt-3 flex items-center gap-1 border-t pt-2"><button type="button" title={`与${item.name}聊天`} aria-label={`与${item.name}聊天`} onClick={() => openRoleChatFromCard(item)} className="rounded-md p-1.5 text-brand hover:bg-brand-soft"><MessageCircle className="size-4" /></button><button type="button" title="管理表情包" onClick={() => { setStickerRole(item); setStickerCategory("卖萌"); }} className="inline-flex items-center gap-1 rounded-md px-2 py-1.5 text-xs text-muted-foreground hover:bg-hover hover:text-brand"><ImagePlus className="size-4" />表情包</button>{!item.isPreset && <><button type="button" title="管理关联素材集" onClick={() => { setMaterialRole(item); setMaterialSetIds(item.materialSetIds || []); }} className="inline-flex items-center gap-1 rounded-md px-2 py-1.5 text-xs text-muted-foreground hover:bg-hover hover:text-brand"><Plus className="size-4" />素材集</button><button type="button" title="编辑角色" onClick={() => setEditingRole({ ...item, aliases: [...item.aliases], dialogueExamples: [...item.dialogueExamples] })} className="rounded-md p-1.5 text-muted-foreground hover:bg-hover hover:text-brand"><Pencil className="size-4" /></button><button type="button" title="删除角色" onClick={() => { setSelectedRole(item.id); setTimeout(() => void deleteRole(), 0); }} className="rounded-md p-1.5 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"><Trash2 className="size-4" /></button></>}</div>{!item.isPreset && (item.materialDirty || item.materialUpdateStatus === "failed" || item.materialUpdateStatus === "queued" || item.materialUpdateStatus === "running") && <div className="mt-2 border-t pt-2">{item.materialUpdateStatus === "queued" || item.materialUpdateStatus === "running" ? <p className="text-xs font-medium text-brand">更新中…</p> : <button type="button" disabled={busy} onClick={() => void refreshRole(item)} className="text-xs font-medium text-brand hover:underline">{item.materialUpdateStatus === "failed" ? "重新更新角色" : "素材集已变更，更新角色"}</button>}{item.materialUpdateStatus === "failed" && item.materialUpdateError && <p className="mt-1 line-clamp-2 text-xs text-destructive">{item.materialUpdateError}</p>}</div>}</article>)}</div>}
            </section>}
          </aside>}
        </div>
        }
      </div>
    </main>
  );
}
