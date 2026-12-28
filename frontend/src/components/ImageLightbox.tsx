import { useEffect, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";

export type LightboxImage = {
  src: string;
  alt?: string;
  subtitle?: string;
  footer?: ReactNode;
};

export default function ImageLightbox({
  image,
  onClose,
}: {
  image: LightboxImage | null;
  onClose: () => void;
}) {
  useEffect(() => {
    if (!image) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [image, onClose]);

  if (!image || typeof document === "undefined") return null;

  return createPortal(
    <div
      className="global-image-lightbox"
      role="dialog"
      aria-modal="true"
      aria-label={image.alt ? `大图预览：${image.alt}` : "图片放大预览"}
      onClick={(e) => {
        e.stopPropagation();
        onClose();
      }}
    >
      <div
        className="global-image-lightbox-inner"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="global-image-lightbox-head">
          <div style={{ minWidth: 0 }}>
            {image.alt && <strong title={image.alt}>{image.alt}</strong>}
            {image.subtitle && <small className="muted">{image.subtitle}</small>}
          </div>
          <button
            type="button"
            className="icon-button modal-close-btn"
            aria-label="关闭大图预览"
            title="关闭"
            onClick={onClose}
          >
            <X size={18} strokeWidth={2.4} />
          </button>
        </div>
        <div className="global-image-lightbox-stage">
          <img
            src={image.src}
            alt={image.alt || "大图预览"}
            referrerPolicy="no-referrer"
          />
        </div>
        {image.footer && (
          <div className="global-image-lightbox-foot">{image.footer}</div>
        )}
      </div>
    </div>,
    document.body,
  );
}
