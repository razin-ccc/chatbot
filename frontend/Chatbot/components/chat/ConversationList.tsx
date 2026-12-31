"use client";

import { useState } from "react";
import { Check, Loader2, MessageSquarePlus, Pencil, Trash2, X } from "lucide-react";
import { formatConversationDate } from "@/lib/formatDate";
import { cn } from "@/lib/utils";
import type { Conversation } from "@/types/conversation";

type ConversationListProps = {
  conversations: Conversation[];
  activeId: string | null;
  deletingId?: string | null;
  onSelect: (id: string) => void;
  onNewChat: () => void;
  onRename?: (id: string, title: string) => Promise<Conversation | null>;
  onDelete?: (id: string) => Promise<boolean>;
  isLoading?: boolean;
  isSwitching?: boolean;
};

export function ConversationList({
  conversations,
  activeId,
  deletingId = null,
  onSelect,
  onNewChat,
  onRename,
  onDelete,
  isLoading = false,
  isSwitching = false,
}: ConversationListProps) {
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const [isRenaming, setIsRenaming] = useState(false);

  const startEditing = (item: Conversation) => {
    setEditingId(item.id);
    setDraftTitle(item.title ?? "New Conversation");
  };

  const cancelEditing = () => {
    setEditingId(null);
    setDraftTitle("");
  };

  const submitRename = async (id: string) => {
    if (!onRename || isRenaming) return;
    const trimmed = draftTitle.trim();
    if (!trimmed) return;
    setIsRenaming(true);
    try {
      const updated = await onRename(id, trimmed);
      if (updated) {
        cancelEditing();
      }
    } finally {
      setIsRenaming(false);
    }
  };

  return (
    <nav
      aria-label="Conversations"
      className="flex h-full min-h-0 flex-col bg-card"
    >
      <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-4">
        <div>
          <h2 className="text-sm font-semibold text-foreground">History</h2>
          <p className="text-xs text-muted-foreground">
            {conversations.length} conversation
            {conversations.length === 1 ? "" : "s"}
          </p>
        </div>
        <button
          type="button"
          onClick={onNewChat}
          disabled={isLoading || isSwitching}
          aria-label="Start new chat"
          className={cn(
            "flex h-11 w-11 shrink-0 items-center justify-center rounded-xl",
            "bg-primary text-primary-foreground transition-colors",
            "hover:bg-primary/90",
            "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            "disabled:cursor-not-allowed disabled:opacity-50"
          )}
        >
          <MessageSquarePlus className="h-5 w-5" aria-hidden />
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-2">
        {isLoading ? (
          <p className="px-3 py-6 text-center text-sm text-muted-foreground">
            Loading conversations…
          </p>
        ) : conversations.length === 0 ? (
          <div className="flex flex-col items-center gap-3 px-3 py-8 text-center">
            <p className="text-sm text-muted-foreground">
              No conversations yet.
            </p>
            <button
              type="button"
              onClick={onNewChat}
              className="rounded-lg bg-primary px-4 py-2.5 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              Start your first chat
            </button>
          </div>
        ) : (
          <ul role="list" className="space-y-1">
            {conversations.map((item) => {
              const isActive = item.id === activeId;
              const isDeleting = deletingId === item.id;
              const isEditing = editingId === item.id;

              if (isEditing) {
                return (
                  <li
                    key={item.id}
                    className="flex items-center gap-1 rounded-xl border border-border bg-background p-2"
                  >
                    <input
                      type="text"
                      value={draftTitle}
                      maxLength={100}
                      onChange={(e) => setDraftTitle(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          void submitRename(item.id);
                        } else if (e.key === "Escape") {
                          cancelEditing();
                        }
                      }}
                      aria-label="Conversation title"
                      autoFocus
                      disabled={isRenaming}
                      className="min-w-0 flex-1 rounded-md border border-input bg-card px-2 py-1 text-sm text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    />
                    <button
                      type="button"
                      onClick={() => void submitRename(item.id)}
                      disabled={isRenaming || !draftTitle.trim()}
                      aria-label="Save title"
                      className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-emerald-600 hover:bg-muted disabled:opacity-50"
                    >
                      <Check className="h-4 w-4" aria-hidden />
                    </button>
                    <button
                      type="button"
                      onClick={cancelEditing}
                      disabled={isRenaming}
                      aria-label="Cancel rename"
                      className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted"
                    >
                      <X className="h-4 w-4" aria-hidden />
                    </button>
                  </li>
                );
              }

              return (
                <li key={item.id} className="group relative flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => onSelect(item.id)}
                    disabled={isSwitching || isDeleting}
                    aria-current={isActive ? "true" : undefined}
                    className={cn(
                      "flex min-h-11 min-w-0 flex-1 flex-col gap-0.5 rounded-xl px-3 py-3 text-left transition-colors",
                      "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                      "disabled:cursor-not-allowed disabled:opacity-50",
                      isActive
                        ? "bg-primary/10 text-foreground ring-1 ring-primary/20"
                        : "text-foreground hover:bg-muted"
                    )}
                  >
                    <span className="line-clamp-1 text-sm font-medium">
                      {item.title ?? "New Conversation"}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {formatConversationDate(item.created_at)}
                    </span>
                    <span
                      className="truncate font-mono text-[10px] text-muted-foreground/80"
                      title={item.id}
                    >
                      {item.id.slice(0, 8)}…
                    </span>
                  </button>
                  {(onRename || onDelete) && (
                    <div className="flex shrink-0 items-center gap-0.5 pr-1">
                      {onRename && (
                        <button
                          type="button"
                          onClick={() => startEditing(item)}
                          disabled={isSwitching || isDeleting}
                          aria-label={`Rename ${item.title ?? "conversation"}`}
                          className="flex h-8 w-8 items-center justify-center rounded-lg text-muted-foreground opacity-70 transition-opacity hover:bg-muted hover:text-foreground group-hover:opacity-100 disabled:opacity-40"
                        >
                          <Pencil className="h-3.5 w-3.5" aria-hidden />
                        </button>
                      )}
                      {onDelete && (
                        <button
                          type="button"
                          onClick={() => void onDelete(item.id)}
                          disabled={isSwitching || isDeleting}
                          aria-label={`Delete ${item.title ?? "conversation"}`}
                          className="flex h-8 w-8 items-center justify-center rounded-lg text-muted-foreground opacity-70 transition-opacity hover:bg-muted hover:text-destructive group-hover:opacity-100 disabled:opacity-40"
                        >
                          {isDeleting ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                          ) : (
                            <Trash2 className="h-3.5 w-3.5" aria-hidden />
                          )}
                        </button>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </nav>
  );
}
