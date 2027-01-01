import { useEffect, useMemo, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ChevronLeft, ChevronRight, X } from "lucide-react";

export type LightboxSlide = {
  src: string;
  alt?: string;
  subtitle?: string;
  fallbackSrc?: string;
};

export type LightboxImage = {
  src: string;
  alt?: string;
  subtitle?: string;
  fallbackSrc?: string;
  footer?: ReactNode;
  images?: LightboxSlide[];
  initialIndex?: number;
  galleryKey?: string;
  loadingMore?: boolean;
};

export default function ImageLightbox({
  image,
  onClose,
}: {
  image: LightboxImage | null;
  onClose: () => void;
}) {
  const slides = useMemo<LightboxSlide[]>(() => {
    if (!image) return [];
    if (Array.isArray(image.images) && image.images.length > 0) {
      return image.images.filter((item) => item && item.src);
    }
    return image.src
      ? [{ src: image.src, alt: image.alt, subtitle: image.subtitle, fallbackSrc: image.fallbackSrc }]
      : [];
  }, [image]);

  const galleryIdentity = image
    ? image.galleryKey || `${image.src}::${image.initialIndex ?? 0}`
    : "";

  const [index, setIndex] = useState(0);

  useEffect(() => {
    if (!image) {
      setIndex(0);
      return;
    }
    const maxIdx = Math.max(0, slides.length - 1);
    const nextIdx = Math.max(0, Math.min(maxIdx, Number(image.initialIndex ?? 0)));
    setIndex(nextIdx);
    // Reset only when opening a different gallery/image, not when async slides arrive for the same gallery
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [galleryIdentity]);

  useEffect(() => {
    if (slides.length > 0 && index >= slides.length) {
      setIndex(slides.length - 1);
    }
  }, [slides.length, index]);

  const total = slides.length;
  const hasMultiple = total > 1;
  const goPrev = () => {
    if (total <= 1) return;
    setIndex((cur) => (cur - 1 + total) % total);
  };
  const goNext = () => {
    if (total <= 1) return;
    setIndex((cur) => (cur + 1) % total);
  };

  useEffect(() => {
    if (!image) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose();
      } else if (e.key === "ArrowLeft" && total > 1) {
        e.preventDefault();
        e.stopPropagation();
        setIndex((cur) => (cur - 1 + total) % total);
      } else if (e.key === "ArrowRight" && total > 1) {
        e.preventDefault();
        e.stopPropagation();
        setIndex((cur) => (cur + 1) % total);
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [image, onClose, total]);

  if (!image || slides.length === 0 || typeof document === "undefined") return null;

  const active = slides[Math.max(0, Math.min(slides.length - 1, index))];
  const titleText = active.alt || image.alt || "";
  const subtitleText = active.subtitle ?? image.subtitle;

  return createPortal(
    <div
      className="global-image-lightbox"
      role="dialog"
      aria-modal="true"
      aria-label={titleText ? `大图预览：${titleText}` : "图片放大预览"}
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
          <div style={{ minWidth: 0, display: "flex", flexDirection: "column", gap: 2 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
              {titleText && <strong title={titleText}>{titleText}</strong>}
              {hasMultiple && (
                <span className="global-image-lightbox-counter">
                  {index + 1} / {total}
                </span>
              )}
              {image.loadingMore && (
                <span className="global-image-lightbox-loading">正在加载更多配图…</span>
              )}
            </div>
            {subtitleText && <small className="muted">{subtitleText}</small>}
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
          {hasMultiple && (
            <button
              type="button"
              className="global-image-lightbox-nav is-prev"
              aria-label="上一张"
              title="上一张（←）"
              onClick={goPrev}
            >
              <ChevronLeft size={22} strokeWidth={2.5} />
            </button>
          )}
          <img
            key={`${active.src}-${index}`}
            src={active.src}
            alt={titleText || "大图预览"}
            referrerPolicy="no-referrer"
            onError={(e) => {
              if (!e.currentTarget.dataset.fallbackUsed && active.fallbackSrc && e.currentTarget.src !== active.fallbackSrc) {
                e.currentTarget.dataset.fallbackUsed = "1";
                e.currentTarget.src = active.fallbackSrc;
              }
            }}
          />
          {hasMultiple && (
            <button
              type="button"
              className="global-image-lightbox-nav is-next"
              aria-label="下一张"
              title="下一张（→）"
              onClick={goNext}
            >
              <ChevronRight size={22} strokeWidth={2.5} />
            </button>
          )}
        </div>
        {hasMultiple && (
          <div className="global-image-lightbox-thumbs" role="tablist" aria-label="图片列表">
            {slides.map((slide, i) => (
              <button
                key={`${slide.src}-${i}`}
                type="button"
                role="tab"
                aria-selected={i === index}
                aria-label={`查看第 ${i + 1} 张图片`}
                className={"global-image-lightbox-thumb" + (i === index ? " is-active" : "")}
                onClick={() => setIndex(i)}
              >
                <img src={slide.src} alt={`缩略图 ${i + 1}`} referrerPolicy="no-referrer" loading="lazy" />
                <span>{i + 1}</span>
              </button>
            ))}
          </div>
        )}
        {image.footer && (
          <div className="global-image-lightbox-foot">{image.footer}</div>
        )}
      </div>
    </div>,
    document.body,
  );
}
