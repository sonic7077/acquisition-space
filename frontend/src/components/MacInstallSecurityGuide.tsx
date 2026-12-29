import { useState } from "react";
import { ShieldAlert, ZoomIn } from "lucide-react";
import macosGuideImg from "../assets/macos-privacy-security-guide.png";
import ImageLightbox from "./ImageLightbox";

type Props = {
  filename?: string | null;
  title?: string;
};

export default function MacInstallSecurityGuide({
  filename,
  title = "macOS 安装说明：需在「隐私与安全性」中确认放行后才能正常安装",
}: Props) {
  const [zoomOpen, setZoomOpen] = useState(false);
  const pkgName = String(filename || "").trim() || "AcquisitionAgent-macOS.pkg";

  return (
    <>
      <div
        data-testid="macos-privacy-security-guide"
        style={{
          border: "1px solid #f59e0b",
          background: "#fffbeb",
          borderRadius: 10,
          padding: "12px 14px",
          color: "#78350f",
          display: "grid",
          gap: 10,
          fontSize: 13,
        }}
      >
        <strong style={{ display: "flex", alignItems: "center", gap: 6, lineHeight: 1.4 }}>
          <ShieldAlert size={15} style={{ flexShrink: 0 }} />
          <span>{title}</span>
        </strong>

        <ol style={{ margin: 0, paddingLeft: 20, display: "grid", gap: 5, lineHeight: 1.5 }}>
          <li>
            双击下载的 <code>{pkgName}</code>，若系统拦截提示
            <strong>「未打开 / 无法打开…，Apple 无法验证是否包含恶意软件」</strong>，请点击
            <strong>「完成 / 好」</strong>（<strong>切勿点击“移到废纸篓”</strong>）。
          </li>
          <li>
            点击屏幕左上角 <strong>🍎 苹果菜单 → 系统设置（System Settings）→ 隐私与安全性（Privacy &amp; Security）</strong>。
          </li>
          <li>
            在右侧页面向下滚动到 <strong>「安全性」</strong> 区域，找到提示
            <code>已阻止“{pkgName}”</code>，点击右侧的 <strong>「仍要打开（Open Anyway）」</strong>。
          </li>
          <li>
            在二次确认弹窗中点击 <strong>「仍要打开」</strong>，输入开机密码（或验证触控 ID）后按安装向导点「继续 → 安装」即可完成（安装后自动常驻顶部菜单栏）。
          </li>
        </ol>

        <div style={{ position: "relative" }}>
          <img
            src={macosGuideImg}
            alt="macOS 隐私与安全性放行安装操作图示：① 拦截弹窗点完成 → ② 系统设置选隐私与安全性 → ③ 安全性点仍要打开 → ④ 二次弹窗确认并验证密码"
            onClick={() => setZoomOpen(true)}
            style={{
              width: "100%",
              display: "block",
              borderRadius: 8,
              border: "1px solid #fcd34d",
              cursor: "zoom-in",
              background: "#ffffff",
            }}
          />
          <button
            type="button"
            onClick={() => setZoomOpen(true)}
            style={{
              position: "absolute",
              right: 8,
              bottom: 8,
              padding: "4px 9px",
              fontSize: 12,
              background: "rgba(15, 23, 42, 0.8)",
              color: "#ffffff",
              border: "none",
              borderRadius: 6,
              display: "inline-flex",
              alignItems: "center",
              gap: 4,
              cursor: "pointer",
            }}
          >
            <ZoomIn size={12} /> 点击放大看清步骤
          </button>
        </div>

        <small style={{ color: "#92400e", lineHeight: 1.45 }}>
          提示：macOS 13/14 也可在访达（Finder）中右键安装包 →「打开」快速放行；若弹出「已添加后台登录项」通知，保持允许即可实现开机自启。
        </small>
      </div>

      <ImageLightbox
        image={
          zoomOpen
            ? {
                src: macosGuideImg,
                alt: "macOS 隐私与安全性放行安装操作图示",
                subtitle: "① 拦截弹窗点「完成」→ ② 系统设置「隐私与安全性」→ ③「安全性」点「仍要打开」→ ④ 二次确认并验证密码",
              }
            : null
        }
        onClose={() => setZoomOpen(false)}
      />
    </>
  );
}
