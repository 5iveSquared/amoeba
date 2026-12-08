"use client";

import { useRef, useState } from "react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ApiProblemError } from "@/lib/api";
import type { FileObjectRead, ProductImageRead } from "@/components/commerce/types";
import { Button } from "@/components/ui/Button";

type Props = {
  businessId: string;
  client: AmoebaApiClient;
  images: ProductImageRead[];
  productId: string;
  onImagesChange: (images: ProductImageRead[]) => void;
  disabled?: boolean;
};

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function ImageUploader({ businessId, client, images, productId, onImagesChange, disabled }: Props) {
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const mainImage = images.find((img) => img.relationship === "main_image");
  const galleryImages = images.filter((img) => img.relationship === "gallery");

  async function handleFiles(files: FileList | null, relationship: "main_image" | "gallery") {
    if (!files || files.length === 0) return;
    setUploading(true);
    setError(null);

    try {
      const results: ProductImageRead[] = [];
      for (const file of Array.from(files)) {
        const formData = new FormData();
        formData.append("file", file);

        const uploadResponse = await client.upload<FileObjectRead>(
          `/v1/businesses/${businessId}/uploads`,
          formData
        );
        const fileObj = uploadResponse.data;

        const linkResponse = await client.post<ProductImageRead>(
          `/v1/businesses/${businessId}/products/${productId}/images`,
          { file_object_id: fileObj.id, relationship }
        );
        results.push(linkResponse.data);
      }

      let updatedImages = [...images];
      if (relationship === "main_image") {
        updatedImages = updatedImages.filter((img) => img.relationship !== "main_image");
      }
      onImagesChange([...updatedImages, ...results]);
    } catch (caught) {
      setError(caught instanceof ApiProblemError ? caught.detail : "Upload failed. Please try again.");
    } finally {
      setUploading(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  async function removeImage(linkId: string) {
    try {
      await client.delete(`/v1/businesses/${businessId}/products/${productId}/images/${linkId}`);
      onImagesChange(images.filter((img) => img.id !== linkId));
    } catch (caught) {
      setError(caught instanceof ApiProblemError ? caught.detail : "Could not remove image.");
    }
  }

  const apiBase = process.env.NEXT_PUBLIC_AMOEBA_API_URL?.replace(/\/$/, "") ?? "";

  return (
    <div>
      {error ? (
        <p className="text-[#ffaaa2] mb-2" role="alert">{error}</p>
      ) : null}

      {/* Main image */}
      <div className="mb-3.5">
        <p className="text-muted text-xs font-bold uppercase tracking-[0.08em] mb-2">Main image</p>
        {mainImage ? (
          <div className="relative inline-block">
            <img
              src={mainImage.public_url ? `${apiBase}${mainImage.public_url}` : `${apiBase}${mainImage.file_url}`}
              alt={mainImage.original_filename ?? "Product image"}
              className="w-[160px] h-[160px] object-cover rounded border border-line"
            />
            {!disabled ? (
              <button
                type="button"
                className="absolute -top-2 -right-2 w-6 h-6 rounded-full border border-line bg-panel text-muted text-xs flex items-center justify-center hover:text-[#ffaaa2] hover:border-red/50"
                onClick={() => void removeImage(mainImage.id)}
                aria-label="Remove main image"
              >
                ×
              </button>
            ) : null}
          </div>
        ) : (
          <Button
            type="button"
            disabled={disabled || uploading}
            variant="ghost"
            onClick={() => {
              if (inputRef.current) {
                inputRef.current.dataset.rel = "main_image";
                inputRef.current.multiple = false;
                inputRef.current.click();
              }
            }}
          >
            {uploading ? "Uploading…" : "Upload main image"}
          </Button>
        )}
      </div>

      {/* Gallery */}
      <div>
        <p className="text-muted text-xs font-bold uppercase tracking-[0.08em] mb-2">Gallery</p>
        <div className="flex flex-wrap gap-3">
          {galleryImages.map((img) => (
            <div key={img.id} className="relative">
              <img
                src={img.public_url ? `${apiBase}${img.public_url}` : `${apiBase}${img.file_url}`}
                alt={img.original_filename ?? "Gallery image"}
                className="w-[100px] h-[100px] object-cover rounded border border-line"
              />
              {!disabled ? (
                <button
                  type="button"
                  className="absolute -top-2 -right-2 w-6 h-6 rounded-full border border-line bg-panel text-muted text-xs flex items-center justify-center hover:text-[#ffaaa2] hover:border-red/50"
                  onClick={() => void removeImage(img.id)}
                  aria-label={`Remove ${img.original_filename ?? "gallery image"}`}
                >
                  ×
                </button>
              ) : null}
              <p className="mt-1 text-[10px] text-faint max-w-[100px] truncate">{img.original_filename ?? "image"}</p>
            </div>
          ))}
          {!disabled ? (
            <button
              type="button"
              disabled={uploading}
              className="w-[100px] h-[100px] rounded border border-line border-dashed text-faint text-xs flex flex-col items-center justify-center gap-1 hover:border-teal/40 hover:text-muted"
              onClick={() => {
                if (inputRef.current) {
                  inputRef.current.dataset.rel = "gallery";
                  inputRef.current.multiple = true;
                  inputRef.current.click();
                }
              }}
            >
              {uploading ? "…" : (
                <>
                  <span className="text-lg leading-none">+</span>
                  <span>Add image</span>
                </>
              )}
            </button>
          ) : null}
        </div>
      </div>

      <input
        ref={inputRef}
        type="file"
        accept="image/jpeg,image/png,image/webp,image/gif"
        className="hidden"
        onChange={(e) => {
          const rel = (e.currentTarget.dataset.rel as "main_image" | "gallery") ?? "gallery";
          void handleFiles(e.currentTarget.files, rel);
        }}
      />

      {images.length > 0 ? (
        <div className="mt-3 pt-3 border-t border-line">
          <p className="text-muted text-xs font-bold uppercase tracking-[0.08em] mb-1.5">Copy URL for website use</p>
          {images.map((img) => (
            <div key={img.id} className="flex items-center gap-2 mb-1">
              <span className="text-xs text-faint">{img.relationship === "main_image" ? "Main" : "Gallery"}</span>
              <code className="flex-1 text-xs text-muted truncate bg-panel border border-line rounded px-2 py-0.5">
                {img.public_url ? `${apiBase}${img.public_url}` : `${apiBase}${img.file_url}`}
              </code>
              <button
                type="button"
                className="text-xs text-teal hover:text-text"
                aria-label={`Copy URL for ${img.original_filename ?? "image"}`}
                onClick={() => {
                  const url = img.public_url ? `${apiBase}${img.public_url}` : `${apiBase}${img.file_url}`;
                  void navigator.clipboard.writeText(url);
                }}
              >
                Copy
              </button>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
