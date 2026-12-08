"use client";

import { useRef, useState } from "react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ApiProblemError } from "@/lib/api";
import type { FileObjectRead, OrderAttachmentRead } from "@/components/commerce/types";
import { Button } from "@/components/ui/Button";

type Props = {
  businessId: string;
  client: AmoebaApiClient;
  attachments: OrderAttachmentRead[];
  orderId: string;
  onAttachmentsChange: (attachments: OrderAttachmentRead[]) => void;
  disabled?: boolean;
};

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function fileIcon(contentType: string): string {
  if (contentType.startsWith("image/")) return "🖼";
  if (contentType === "application/pdf") return "📄";
  if (contentType.includes("word")) return "📝";
  if (contentType.includes("excel") || contentType.includes("spreadsheet")) return "📊";
  return "📎";
}

export function FileUploader({ businessId, client, attachments, orderId, onAttachmentsChange, disabled }: Props) {
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  async function handleFiles(files: FileList | null) {
    if (!files || files.length === 0) return;
    setUploading(true);
    setError(null);

    try {
      const results: OrderAttachmentRead[] = [];
      for (const file of Array.from(files)) {
        const formData = new FormData();
        formData.append("file", file);

        const uploadResponse = await client.upload<FileObjectRead>(
          `/v1/businesses/${businessId}/uploads`,
          formData
        );
        const fileObj = uploadResponse.data;

        const linkResponse = await client.post<OrderAttachmentRead>(
          `/v1/businesses/${businessId}/orders/${orderId}/attachments`,
          { file_object_id: fileObj.id }
        );
        results.push(linkResponse.data);
      }
      onAttachmentsChange([...attachments, ...results]);
    } catch (caught) {
      setError(caught instanceof ApiProblemError ? caught.detail : "Upload failed. Please try again.");
    } finally {
      setUploading(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  async function removeAttachment(linkId: string) {
    try {
      await client.delete(`/v1/businesses/${businessId}/orders/${orderId}/attachments/${linkId}`);
      onAttachmentsChange(attachments.filter((a) => a.id !== linkId));
    } catch (caught) {
      setError(caught instanceof ApiProblemError ? caught.detail : "Could not remove attachment.");
    }
  }

  async function downloadFile(attachment: OrderAttachmentRead) {
    if (downloading) return;
    setDownloading(attachment.id);
    try {
      const { blob, filename } = await client.downloadBlob(attachment.file_url);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      setError("Could not download the file.");
    } finally {
      setDownloading(null);
    }
  }

  return (
    <div>
      {error ? (
        <p className="text-[#ffaaa2] mb-2" role="alert">{error}</p>
      ) : null}

      {attachments.length === 0 ? (
        <p className="text-muted leading-normal">No files attached.</p>
      ) : (
        <ul className="list-none m-0 p-0 mb-3">
          {attachments.map((att) => (
            <li key={att.id} className="flex items-center gap-3 py-2 border-b border-[rgba(117,205,197,0.1)] last:border-b-0">
              <span className="text-lg leading-none">{fileIcon(att.content_type)}</span>
              <div className="flex-1 min-w-0">
                <p className="text-sm truncate">{att.original_filename ?? "Unnamed file"}</p>
                <p className="text-xs text-faint">{formatBytes(att.size_bytes)} · {att.content_type}</p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className="text-xs text-teal hover:text-text"
                  disabled={downloading === att.id}
                  aria-label={`Download ${att.original_filename ?? "attachment"}`}
                  onClick={() => void downloadFile(att)}
                >
                  {downloading === att.id ? "…" : "Download"}
                </button>
                {!disabled ? (
                  <button
                    type="button"
                    className="text-xs text-faint hover:text-[#ffaaa2]"
                    aria-label={`Remove ${att.original_filename ?? "attachment"}`}
                    onClick={() => void removeAttachment(att.id)}
                  >
                    Remove
                  </button>
                ) : null}
              </div>
            </li>
          ))}
        </ul>
      )}

      {!disabled ? (
        <Button
          type="button"
          disabled={uploading}
          variant="ghost"
          onClick={() => inputRef.current?.click()}
        >
          {uploading ? "Uploading…" : "Attach file"}
        </Button>
      ) : null}

      <input
        ref={inputRef}
        type="file"
        multiple
        accept="image/jpeg,image/png,image/webp,application/pdf,application/msword,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.ms-excel,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/plain,text/csv"
        className="hidden"
        onChange={(e) => void handleFiles(e.currentTarget.files)}
      />
    </div>
  );
}
