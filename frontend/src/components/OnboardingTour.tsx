import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, CheckCircle2, Compass, Sparkles, X } from 'lucide-react';

export interface TourStep {
  id: string;
  page: string;
  selector: string;
  title: string;
  body: string;
  hint?: string;
  preferredPlacement?: 'bottom' | 'top' | 'right';
}

const TOUR_STEPS: TourStep[] = [
  {
    id: 'boss-name',
    page: 'writers',
    selector: '[data-tour="boss-name-input"]',
    title: '填写老板名称',
    body: '欢迎首次进入获客空间！先在这里输入你的老板名称（如「张总」「小林」），后续生成的《老板说明书》与视频左上角名片都会使用这个名称。',
    hint: '可直接在此框内填写后再点「下一步」，或先点「下一步」快速浏览全流程。',
    preferredPlacement: 'bottom',
  },
  {
    id: 'boss-industry',
    page: 'writers',
    selector: '[data-tour="boss-industry-row"]',
    title: '填写所属行业并点击「确认」',
    body: '输入你所在的行业（如「保险」「宠物」「财税咨询」）并点击右侧「确认」，系统将按行业生成下方参考示例；Lv.0 破土萌芽还会同步填好 2 项核心问题。',
    hint: '未点击「确认」前下方参考示例为空，确认后立即自动生成。',
    preferredPlacement: 'bottom',
  },
  {
    id: 'boss-generate',
    page: 'writers',
    selector: '[data-tour="boss-generate-btn"], [data-tour="boss-card-actions"]',
    title: '生成专属《老板说明书》',
    body: '核对或微调当前阶段问题后点击「生成老板说明书」，将自动同步至共享知识库并赋能写手；完成后右上角将切换为「编辑档案」和「注销档案」。',
    preferredPlacement: 'top',
  },
  {
    id: 'topics-search',
    page: 'materials',
    selector: '[data-tour="topics-search-area"]',
    title: '去选题库搜小号高赞爆款',
    body: '输入 1–5 个业务关键词即可跨平台采集素材；系统默认已勾选「优先筛选小号高赞爆款」，并支持「按人设校准搜索词」与一键「调用写手」。',
    preferredPlacement: 'bottom',
  },
  {
    id: 'review-drafts',
    page: 'drafts',
    selector: '[data-tour="nav-drafts"]',
    title: '审稿体检与适配改写',
    body: '写手生成的通用母稿会流转到「审稿」，支持合规体检、复刻口播及公众号/贴图/朋友圈改写；核对事实无误后点「确认通过」自动流转下一步。',
    preferredPlacement: 'right',
  },
  {
    id: 'media-assets',
    page: 'assets',
    selector: '[data-tour="nav-assets"]',
    title: '待发布任务生成视频与配音',
    body: '过审稿件自动进入「待发布任务」，可一键衍生多平台子稿，生成像素风（默认 9:16）或数字人视频与封面，并自选 MiniMax / 禅境个人音色试听。',
    preferredPlacement: 'right',
  },
  {
    id: 'career-growth',
    page: 'dashboard',
    selector: '[data-tour="dashboard-career-growth"], [data-tour="nav-dashboard"]',
    title: '持续实战，解锁高阶人设',
    body: '随着你持续过审稿件、手改打磨与生成发布，成长值达标后可点击「内容成长分析」由系统引领从 Lv.0 破土萌芽逐步升级至 Lv.4 独当一面！',
    preferredPlacement: 'bottom',
  },
];

export function tourStorageKey(userId: string) {
  return `acq_onboarding_tour_v1_${userId}`;
}

export function tourAutoOnDashboardKey(userId: string) {
  return `acq_onboarding_tour_auto_dashboard_v1_${userId}`;
}

export function isTourAutoOnDashboard(userId: string): boolean {
  try {
    const val = window.localStorage.getItem(tourAutoOnDashboardKey(userId));
    return val === null ? true : val !== '0';
  } catch {
    return true;
  }
}

export function setTourAutoOnDashboard(userId: string, enabled: boolean) {
  try {
    window.localStorage.setItem(tourAutoOnDashboardKey(userId), enabled ? '1' : '0');
  } catch {
    // ignore storage errors
  }
}

export function isTourCompleted(userId: string): boolean {
  try {
    return window.localStorage.getItem(tourStorageKey(userId)) === 'done';
  } catch {
    return false;
  }
}

export function markTourCompleted(userId: string) {
  try {
    window.localStorage.setItem(tourStorageKey(userId), 'done');
  } catch {
    // ignore storage errors
  }
}

interface RectBox {
  top: number;
  left: number;
  width: number;
  height: number;
  right: number;
  bottom: number;
}

interface OnboardingTourProps {
  open: boolean;
  userId: string;
  currentPage: string;
  can: (page: string) => boolean;
  go: (page: string) => void;
  onClose: () => void;
}

const PAD = 7;

export default function OnboardingTour({
  open,
  userId,
  currentPage,
  can,
  go,
  onClose,
}: OnboardingTourProps) {
  const steps = useMemo(() => TOUR_STEPS.filter((s) => can(s.page)), [can]);
  const [stepIdx, setStepIdx] = useState(0);
  const [targetRect, setTargetRect] = useState<RectBox | null>(null);
  const [popoverSize, setPopoverSize] = useState<{ width: number; height: number }>({ width: 368, height: 220 });
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const scrolledStepRef = useRef<string>('');

  const step = steps[stepIdx] || null;

  useEffect(() => {
    if (open) {
      setStepIdx(0);
      scrolledStepRef.current = '';
    }
  }, [open]);

  function finishAndClose() {
    markTourCompleted(userId);
    onClose();
  }

  // Navigate to the step's target page automatically
  useEffect(() => {
    if (!open || !step) return;
    if (step.page && currentPage !== step.page) {
      go(step.page);
    }
  }, [open, step?.id, step?.page, currentPage]);

  // Measure target element continuously across page transitions, scroll & resize
  useEffect(() => {
    if (!open || !step) {
      setTargetRect(null);
      return;
    }
    let cancelled = false;
    let rafId = 0;
    let retryCount = 0;

    const measure = () => {
      if (cancelled) return;
      const el = document.querySelector(step.selector) as HTMLElement | null;
      if (!el) {
        setTargetRect(null);
        if (retryCount < 25) {
          retryCount += 1;
          window.setTimeout(measure, 80);
        }
        return;
      }
      const r = el.getBoundingClientRect();
      if (r.width === 0 && r.height === 0) {
        if (retryCount < 25) {
          retryCount += 1;
          window.setTimeout(measure, 80);
        }
        return;
      }
      if (scrolledStepRef.current !== step.id) {
        scrolledStepRef.current = step.id;
        const inView = r.top >= 80 && r.bottom <= window.innerHeight - 120;
        if (!inView) {
          el.scrollIntoView({ behavior: 'smooth', block: 'center' });
          window.setTimeout(measure, 240);
        }
      }
      const nextRect: RectBox = {
        top: Math.max(4, r.top - PAD),
        left: Math.max(4, r.left - PAD),
        width: Math.min(window.innerWidth - 8, r.width + PAD * 2),
        height: Math.min(window.innerHeight - 8, r.height + PAD * 2),
        right: Math.min(window.innerWidth - 4, r.right + PAD),
        bottom: Math.min(window.innerHeight - 4, r.bottom + PAD),
      };
      setTargetRect(nextRect);
    };

    const scheduleMeasure = () => {
      if (rafId) window.cancelAnimationFrame(rafId);
      rafId = window.requestAnimationFrame(measure);
    };

    const initTimer = window.setTimeout(measure, 90);
    window.addEventListener('resize', scheduleMeasure);
    window.addEventListener('scroll', scheduleMeasure, true);
    const interval = window.setInterval(measure, 450);

    return () => {
      cancelled = true;
      window.clearTimeout(initTimer);
      window.clearInterval(interval);
      if (rafId) window.cancelAnimationFrame(rafId);
      window.removeEventListener('resize', scheduleMeasure);
      window.removeEventListener('scroll', scheduleMeasure, true);
    };
  }, [open, step?.id, step?.selector, currentPage]);

  useLayoutEffect(() => {
    if (!open || !popoverRef.current) return;
    const rect = popoverRef.current.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      setPopoverSize((prev) =>
        Math.abs(prev.width - rect.width) > 2 || Math.abs(prev.height - rect.height) > 2
          ? { width: rect.width, height: rect.height }
          : prev,
      );
    }
  }, [open, stepIdx, targetRect]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        finishAndClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, userId]);

  if (!open || !step || steps.length === 0) return null;

  const vw = typeof window !== 'undefined' ? window.innerWidth : 1280;
  const vh = typeof window !== 'undefined' ? window.innerHeight : 800;
  const cardW = Math.min(372, vw - 24);
  const cardH = popoverSize.height || 220;
  const gap = 14;

  let placement: 'bottom' | 'top' | 'right' | 'center' = 'center';
  let popTop = Math.max(16, (vh - cardH) / 2);
  let popLeft = Math.max(12, (vw - cardW) / 2);
  let arrowStyle: React.CSSProperties | undefined;

  if (targetRect) {
    const canRight = targetRect.right + gap + cardW <= vw - 12;
    const canBottom = targetRect.bottom + gap + cardH <= vh - 12;
    const canTop = targetRect.top - gap - cardH >= 12;

    if (step.preferredPlacement === 'right' && canRight) {
      placement = 'right';
    } else if (step.preferredPlacement === 'top' && canTop) {
      placement = 'top';
    } else if (canBottom) {
      placement = 'bottom';
    } else if (canTop) {
      placement = 'top';
    } else if (canRight) {
      placement = 'right';
    } else {
      placement = 'bottom';
    }

    if (placement === 'bottom') {
      popTop = Math.min(vh - cardH - 12, targetRect.bottom + gap);
      const targetCenterX = targetRect.left + targetRect.width / 2;
      popLeft = Math.max(12, Math.min(vw - cardW - 12, targetCenterX - cardW / 2));
      const arrowLeft = Math.max(20, Math.min(cardW - 24, targetCenterX - popLeft));
      arrowStyle = { left: arrowLeft };
    } else if (placement === 'top') {
      popTop = Math.max(12, targetRect.top - gap - cardH);
      const targetCenterX = targetRect.left + targetRect.width / 2;
      popLeft = Math.max(12, Math.min(vw - cardW - 12, targetCenterX - cardW / 2));
      const arrowLeft = Math.max(20, Math.min(cardW - 24, targetCenterX - popLeft));
      arrowStyle = { left: arrowLeft };
    } else if (placement === 'right') {
      popLeft = Math.min(vw - cardW - 12, targetRect.right + gap);
      const targetCenterY = targetRect.top + targetRect.height / 2;
      popTop = Math.max(12, Math.min(vh - cardH - 12, targetCenterY - cardH / 2));
      const arrowTop = Math.max(20, Math.min(cardH - 24, targetCenterY - popTop));
      arrowStyle = { top: arrowTop };
    }
  }

  const isFirst = stepIdx === 0;
  const isLast = stepIdx === steps.length - 1;

  return (
    <div className="tour-root" role="dialog" aria-modal="false" aria-label="新手操作引导">
      {/* 4-panel spotlight dim mask so the highlighted target stays 100% interactive */}
      {targetRect ? (
        <>
          <div className="tour-mask" style={{ top: 0, left: 0, right: 0, height: targetRect.top }} />
          <div className="tour-mask" style={{ top: targetRect.bottom, left: 0, right: 0, bottom: 0 }} />
          <div
            className="tour-mask"
            style={{ top: targetRect.top, left: 0, width: targetRect.left, height: targetRect.height }}
          />
          <div
            className="tour-mask"
            style={{ top: targetRect.top, left: targetRect.right, right: 0, height: targetRect.height }}
          />
          <div
            className="tour-spotlight-ring"
            style={{
              top: targetRect.top,
              left: targetRect.left,
              width: targetRect.width,
              height: targetRect.height,
            }}
          />
        </>
      ) : (
        <div className="tour-mask" style={{ inset: 0 }} />
      )}

      <div
        ref={popoverRef}
        className={`tour-popover placement-${placement}`}
        style={{ top: popTop, left: popLeft, width: cardW }}
      >
        {placement !== 'center' && <span className="tour-popover-arrow" style={arrowStyle} />}
        <div className="tour-popover-head">
          <div className="tour-step-pill">
            <Compass size={13} />
            <span>操作引导 · 第 {stepIdx + 1} / {steps.length} 步</span>
          </div>
          <button
            type="button"
            className="tour-close-icon"
            aria-label="直接关闭引导"
            title="直接关闭引导"
            onClick={finishAndClose}
          >
            <X size={15} />
          </button>
        </div>
        <h4 className="tour-popover-title">{step.title}</h4>
        <p className="tour-popover-body">{step.body}</p>
        {step.hint && (
          <div className="tour-popover-hint">
            <Sparkles size={13} />
            <span>{step.hint}</span>
          </div>
        )}
        <div className="tour-dots" aria-label="引导进度">
          {steps.map((s, idx) => (
            <button
              key={s.id}
              type="button"
              className={`tour-dot${idx === stepIdx ? ' is-active' : idx < stepIdx ? ' is-done' : ''}`}
              aria-label={`跳至第 ${idx + 1} 步：${s.title}`}
              onClick={() => {
                scrolledStepRef.current = '';
                setStepIdx(idx);
              }}
            />
          ))}
        </div>
        <div className="tour-popover-footer">
          <button type="button" className="tour-skip-btn" onClick={finishAndClose}>
            直接关闭
          </button>
          <div className="tour-nav-btns">
            {!isFirst && (
              <button
                type="button"
                onClick={() => {
                  scrolledStepRef.current = '';
                  setStepIdx((i) => Math.max(0, i - 1));
                }}
              >
                <ArrowLeft size={14} /> 上一步
              </button>
            )}
            <button
              type="button"
              className="primary"
              onClick={() => {
                if (isLast) {
                  finishAndClose();
                } else {
                  scrolledStepRef.current = '';
                  setStepIdx((i) => Math.min(steps.length - 1, i + 1));
                }
              }}
            >
              {isLast ? (
                <>
                  <CheckCircle2 size={14} /> 完成引导
                </>
              ) : (
                <>
                  下一步 <ArrowRight size={14} />
                </>
              )}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
