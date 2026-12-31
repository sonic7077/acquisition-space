"""FastAPI routes for the parallel CRM system (`/api/crm/*`)."""
from __future__ import annotations

import gc
import io
import os
from pathlib import Path, PurePosixPath
import re
import threading
import time
from typing import Any

from fastapi import Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse

from ..db import Record, User, as_record, business_today, live_record, mark_deleted, now, uid
from ..knowledge import shared_documents, text_from
from ..knowledge_categories import ensure_customer_category, is_customer_category
from ..permissions import has_feature
from ..security import can_record
from .ai_pipeline import (
    DEFAULT_SOURCE_TAG_RULES,
    DEFAULT_SUMMARY_SKILL_PROMPT,
    EXCHANGE_FILE_CATEGORIES,
    MEDIA_IMAGE_EXTENSIONS,
    call_crm_vision_llm,
    generate_product_recommendation,
    get_llm_config,
    get_vision_llm_configs,
    is_raw_chat_markdown_summary,
    is_same_family_member_report,
    normalize_conversation_item,
    parse_virtual_export_files,
    parse_wechat_upload_files,
    sanitize_followup_summary_pii,
    scan_local_wechat_export_dir,
    summarize_medical_report,
    synthesize_clean_followup_summary,
)
from .archive_dispatcher import (
    _ensure_family_member_on_customer,
    _extract_coverage_from_policy_text,
    _heuristic_extract_policies_from_text,
    _parse_float_amount,
    _sync_member_health_notes,
    extract_policies_from_document,
    supplement_policy_pdf_with_vision,
    sync_family_member_real_name,
)
from .auto_import import (
    auto_import_settings,
    claim_auto_import,
    is_auto_import_due,
    run_auto_import_in_background,
    server_can_read_dir,
)
from .file_extractor import (
    IMAGE_DECODE_SEMAPHORE,
    _encode_pil_image,
    _open_normalized_rgb_image,
    extract_attachment_text,
)
from .medical_pdf import (
    extract_examinee_name_from_medical_text,
    extract_staff_names_from_medical_text,
    is_generic_member_name,
    normalize_or_upgrade_medical_timeline,
    validate_examinee_name,
)
from .service import (
    CUSTOMER_SOURCES,
    CUSTOMER_TYPES,
    DEAL_STATUSES,
    FOLLOW_GRADE_OPTIONS,
    FOLLOW_LEVELS,
    POLICY_CATEGORIES,
    PROPOSAL_NEEDS,
    approve_review_item,
    archive_and_dispatch_exchange_media,
    archive_customer_exchange_media,
    build_customer_import_template_xlsx,
    cache_crm_file_extraction,
    cancel_wb_command,
    collect_customer_archived_media_shas,
    create_customer,
    create_followup,
    create_wb_command,
    delete_customer_cascade,
    delete_wb_schedule,
    enrich_kb_doc_category,
    ensure_sync_token,
    find_customer_by_wechat,
    find_duplicate_name_customers,
    get_crm_dashboard_summary,
    get_sync_config_row,
    import_customers_from_template_bytes,
    infer_report_date_from_text_or_filename,
    ingest_wechat_conversations,
    ingest_wechat_daily_to_followups,
    is_tag_sourced_customer,
    list_wb_commands,
    list_wb_schedules,
    normalize_custom_wechat_tags,
    normalize_follow_grade,
    public_sync_config,
    pull_wb_commands_for_bot,
    purge_duplicate_chat_kb_docs,
    purge_untagged_customers,
    reanalyze_customer_intent,
    record_wb_schedule_run,
    report_wb_command_result,
    require_crm_row,
    resolve_user_by_sync_token,
    rotate_sync_token,
    save_crm_binary_file,
    send_wecom_crm_reminders,
    smart_sync_local_files_to_customer_kb,
    trigger_wb_schedule_now,
    update_customer,
    upgrade_existing_customers_followups,
    upsert_customer_kb_doc,
    upsert_wb_schedule,
    visible_crm,
)
from .analytics import build_crm_analytics
from .workbuddy_skill import (
    build_oneclick_installer_script,
    build_skill_files_dict,
    build_workbuddy_bootstrap_python_script,
    build_workbuddy_skill_zip,
)
from executor import workbuddy_bridge


def register_crm(app, get_db, current, audit, authenticated_user):
    """Attach all parallel CRM routes to the FastAPI application."""
    sync_jobs_lock = threading.Lock()
    sync_jobs: dict[str, dict[str, Any]] = {}
    app.state.crm_sync_jobs = sync_jobs
    deep_med_lock = threading.Lock()
    deep_med_jobs: set[str] = set()
    app.state.crm_deep_med_jobs = deep_med_jobs
    med_refresh_jobs: dict[str, dict[str, Any]] = {}
    app.state.crm_med_refresh_jobs = med_refresh_jobs

    def _read_crm_file_raw_bytes(db, fp: dict[str, Any]) -> bytes | None:
        """Read raw bytes of a `crm_file` record across local `crm-files` (or legacy `crm_files`) and OSS."""
        dname = str(fp.get('disk_name') or '').strip()
        if not dname or '/' in dname or '\\' in dname:
            return None
        primary_path = Path(app.state.data_dir) / 'crm-files' / dname
        legacy_path = Path(app.state.data_dir) / 'crm_files' / dname
        storage = getattr(app.state, 'storage', None)
        if storage is not None:
            try:
                return storage.read_record_bytes(fp, primary_path, db=db)
            except Exception:
                if legacy_path.is_file():
                    return legacy_path.read_bytes()
                return None
        if primary_path.is_file():
            return primary_path.read_bytes()
        if legacy_path.is_file():
            return legacy_path.read_bytes()
        return None

    def _member_match_tokens(m_name: str, m_rel: str, aliases: list[str] | None = None) -> list[str]:
        alias_list = [str(a).strip() for a in (aliases or []) if str(a).strip()]
        combo = ' '.join([m_name, m_rel, *alias_list]).strip()
        tokens: list[str] = [m_name.strip(), *alias_list]
        if m_rel and m_rel not in ('本人', '父母', '家人', '其他'):
            tokens.append(m_rel.strip())
        if any(k in combo for k in ('妈', '母', '婆婆', '岳母')):
            tokens.extend(['母亲', '妈妈'])
        if any(k in combo for k in ('爸', '父', '公公', '岳父')):
            tokens.extend(['父亲', '爸爸'])
        if m_rel == '配偶' or any(k in combo for k in ('配偶', '老公', '老婆', '丈夫', '妻子', '爱人')):
            tokens.extend(['配偶', '老公', '老婆', '丈夫', '妻子'])
        out: list[str] = []
        for t in tokens:
            tl = t.strip().lower()
            if len(tl) >= 2 and tl not in out:
                out.append(tl)
        return out

    def _resolve_or_probe_member_examinee_name(
        db,
        cust: Record,
        rep_payload: dict[str, Any],
        member_sfs: list[dict[str, Any]],
        *,
        allow_vision_probe: bool = False,
    ) -> tuple[str, bool]:
        """Extract the examinee's real person name from cached medical report texts (or 1-time low-RAM Vision header probe).
        Returns `(real_name, did_vision_probe)`.
        """
        existing_ex = validate_examinee_name(str(rep_payload.get('examinee_name') or ''))
        if not existing_ex:
            existing_ex = validate_examinee_name(str((rep_payload.get('timeline_data') or {}).get('examinee_name') or ''))
        if existing_ex:
            return existing_ex, False

        text_chunks: list[str] = [str(rep_payload.get('raw_text') or '')]
        for sfe in member_sfs[:35]:
            fid = str(sfe.get('file_id') or '').strip()
            if fid:
                frow = db.get(Record, fid)
                if live_record(frow, 'crm_file'):
                    ftxt = str((frow.payload or {}).get('extracted_text') or '').strip()
                    if ftxt:
                        text_chunks.append(ftxt)
            kb_id = str(sfe.get('kb_doc_id') or '').strip()
            if kb_id:
                krow = db.get(Record, kb_id)
                if live_record(krow, 'knowledge'):
                    ktxt = str((krow.payload or {}).get('text') or '').strip()
                    if ktxt:
                        text_chunks.append(ktxt)

        combined_txt = '\n'.join(c for c in text_chunks if c)
        staff_blacklist = extract_staff_names_from_medical_text(combined_txt)
        found_from_text = extract_examinee_name_from_medical_text(combined_txt, extra_blacklist=staff_blacklist)
        if found_from_text:
            return found_from_text, False

        if not allow_vision_probe or bool(rep_payload.get('examinee_name_probed_v1')):
            return '', False

        # One-time low-RAM Vision probe across member medical images (normal-aspect certificates/photos first, then top headers of tall screenshots)
        img_candidates: list[tuple[int, str, dict[str, Any]]] = []
        for sfe in member_sfs[:15]:
            fid = str(sfe.get('file_id') or '').strip()
            if not fid:
                continue
            frow = db.get(Record, fid)
            if not live_record(frow, 'crm_file'):
                continue
            fp = frow.payload or {}
            fname = str(sfe.get('file_name') or fp.get('file_name') or '').strip()
            ext_low = str(fp.get('ext') or PurePosixPath(fname).suffix).lower()
            if ext_low not in MEDIA_IMAGE_EXTENSIONS:
                continue
            fbytes = int(fp.get('bytes') or 0)
            # Prioritize normal-sized photos / diagnosis certificates (< 600 KB or earlier names like `_41_`) first
            priority_key = 0 if (0 < fbytes < 450_000) else 1
            img_candidates.append((priority_key, fname, fp))

        img_candidates.sort(key=lambda item: (item[0], item[1]))
        probe_prompt = (
            '请识别这张医疗检查报告/化验单/病历或诊断证明图片中的【患者/受检人本人真实姓名】。\n'
            '严格注意：绝不要输出“报告者、审核者、检验者、核对者、申请医生、送检医生、医师签名”（如化验单上的检验人员或报告医生）的名字！'
            '只提取“姓名 / 患者姓名 / 病人姓名 / 受检人 / 兹证明___同志”对应的患者本人真实姓名。\n'
            '若图中清晰可见患者本人真实姓名，请严格只输出一行：患者姓名：XXX\n'
            '若该截图中确实未拍到患者本人姓名，请只输出：无'
        )

        for _, fname, fp in img_candidates[:7]:
            header_jpeg: bytes | None = None
            with IMAGE_DECODE_SEMAPHORE:
                raw_b = _read_crm_file_raw_bytes(db, fp)
                if raw_b:
                    img = None
                    crop_img = None
                    try:
                        img = _open_normalized_rgb_image(raw_b)
                        del raw_b
                        if img is not None:
                            w, h = img.size
                            if h > int(w * 2.1):
                                crop_img = img.crop((0, 0, w, min(h, int(w * 1.45))))
                                header_jpeg = _encode_pil_image(crop_img, max_edge=1600, out_format='JPEG', jpeg_quality=88)
                            else:
                                header_jpeg = _encode_pil_image(img, max_edge=2000, out_format='JPEG', jpeg_quality=90)
                    except Exception:
                        header_jpeg = None
                    finally:
                        if crop_img is not None and crop_img is not img:
                            try:
                                crop_img.close()
                            except Exception:
                                pass
                        if img is not None:
                            try:
                                img.close()
                            except Exception:
                                pass
                        gc.collect()
            if not header_jpeg:
                continue
            v_ans = (
                call_crm_vision_llm(
                    app,
                    db,
                    image_bytes=header_jpeg,
                    mime_type='image/jpeg',
                    filename=fname,
                    prompt=probe_prompt,
                    max_tokens=60,
                )
                or ''
            ).strip()
            probed_nm = extract_examinee_name_from_medical_text(v_ans, extra_blacklist=staff_blacklist)
            if not probed_nm and v_ans and v_ans != '无' and '未拍到' not in v_ans:
                probed_nm = validate_examinee_name(v_ans, staff_blacklist)
            if probed_nm:
                return probed_nm, True

        return '', True

    def _collect_member_medical_source_entries(
        db,
        user,
        cust: Record,
        rep_payload: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Gather ALL original medical files belonging to this family member across `source_files`, `file_ids`, and KB docs."""
        cp = cust.payload or {}
        kb_cat_id = cp.get('kb_category_id')
        rep_member = str(rep_payload.get('member_name') or cp.get('name') or '本人').strip()
        rep_rel = str(rep_payload.get('relation') or '本人').strip()
        all_members = list(cp.get('family_members') or [])

        by_fid: dict[str, dict[str, Any]] = {}
        ordered_fids: list[str] = []
        seen_shas: set[str] = set()

        def _register_entry(fid_raw: Any, fname_raw: Any = '', kb_id_raw: Any = '', mkind_raw: Any = '') -> None:
            fid = str(fid_raw or '').strip()
            if not fid:
                return
            frow = db.get(Record, fid)
            if not live_record(frow, 'crm_file'):
                return
            fp = frow.payload or {}
            fname = str(fname_raw or fp.get('file_name') or '').strip()
            ext_low = str(fp.get('ext') or PurePosixPath(fname).suffix).lower()
            if ext_low == '.zip' or fname.lower().endswith('.zip'):
                return
            sha = str(fp.get('sha256') or '').strip()
            if fid in by_fid:
                if kb_id_raw and not by_fid[fid].get('kb_doc_id'):
                    by_fid[fid]['kb_doc_id'] = str(kb_id_raw)
                if fname and not by_fid[fid].get('file_name'):
                    by_fid[fid]['file_name'] = fname
                return
            if sha and sha in seen_shas:
                return
            if sha:
                seen_shas.add(sha)
            mkind = str(mkind_raw or ('image' if ext_low in MEDIA_IMAGE_EXTENSIONS else 'file'))
            by_fid[fid] = {
                'file_id': fid,
                'file_name': fname or f'体检原件_{len(ordered_fids) + 1}{ext_low}',
                'kb_doc_id': str(kb_id_raw or ''),
                'media_kind': mkind,
            }
            ordered_fids.append(fid)

        for sf in (rep_payload.get('source_files') or []):
            if isinstance(sf, dict):
                _register_entry(
                    sf.get('file_id'),
                    sf.get('file_name') or sf.get('inner_path'),
                    sf.get('kb_doc_id'),
                    sf.get('media_kind'),
                )

        raw_fids = list(rep_payload.get('file_ids') or [])
        if rep_payload.get('file_id') and rep_payload['file_id'] not in raw_fids:
            raw_fids.insert(0, rep_payload['file_id'])
        raw_fnames = list(rep_payload.get('file_names') or [])
        for idx, fid in enumerate(raw_fids):
            fn_hint = raw_fnames[idx] if idx < len(raw_fnames) else ''
            _register_entry(fid, fn_hint, '', '')

        is_primary_self = (
            rep_rel == '本人'
            and not any(k in f'{rep_member} {rep_rel}' for k in ('妈', '母', '爸', '父', '配偶', '老公', '老婆', '儿子', '女儿'))
        )
        matched_member_aliases: list[str] = []
        rep_mid = str(rep_payload.get('member_id') or '').strip()
        for om in all_members:
            if (rep_mid and str(om.get('id') or '') == rep_mid) or (
                rep_rel != '本人' and str(om.get('relation') or '').strip() == rep_rel
            ):
                matched_member_aliases.extend(str(a).strip() for a in (om.get('alias_names') or []) if str(a).strip())
        target_tokens = _member_match_tokens(rep_member, rep_rel, aliases=matched_member_aliases)
        other_non_self_tokens: list[str] = []
        for om in all_members:
            om_name = str(om.get('name') or '').strip()
            om_rel = str(om.get('relation') or '').strip()
            om_aliases = [str(a).strip() for a in (om.get('alias_names') or []) if str(a).strip()]
            if om_rel == '本人':
                continue
            for tk in _member_match_tokens(om_name, om_rel, aliases=om_aliases):
                if tk not in other_non_self_tokens:
                    other_non_self_tokens.append(tk)
        for generic_kin in ('母亲', '妈妈', '父亲', '爸爸', '婆婆', '岳母', '公公', '岳父', '配偶', '老公', '老婆', '儿子', '女儿'):
            if generic_kin not in other_non_self_tokens:
                other_non_self_tokens.append(generic_kin)

        known_name_stems = {
            PurePosixPath(str(fn)).stem.strip().lower()
            for fn in (rep_payload.get('file_names') or [])
            if str(fn).strip() and not str(fn).lower().endswith('.zip')
        }

        for d in shared_documents(db, user):
            dp = d.payload or {}
            if not ((kb_cat_id and dp.get('category_id') == kb_cat_id) or dp.get('crm_customer_id') == cust.id):
                continue
            cat_info = enrich_kb_doc_category(dp)
            if cat_info['file_category'] != 'medical' or dp.get('crm_doc_type') == 'medical_report':
                continue
            fid = str(dp.get('crm_file_id') or '').strip()
            if not fid:
                continue
            fn = str(dp.get('file_name') or dp.get('title') or '').strip()
            if fn.lower().endswith('.zip') or str(dp.get('file_ext') or '').lower() == '.zip':
                continue
            if fid in by_fid:
                if not by_fid[fid].get('kb_doc_id'):
                    by_fid[fid]['kb_doc_id'] = d.id
                continue
            hay = ' '.join(
                str(dp.get(k) or '')
                for k in ('title', 'file_name', 'path', 'sender_label', 'context_note')
            ).lower()
            stem_low = PurePosixPath(fn).stem.strip().lower()
            matched_doc = False
            if stem_low and stem_low in known_name_stems:
                matched_doc = True
            elif not is_primary_self:
                matched_doc = bool(target_tokens and any(tk in hay for tk in target_tokens))
            else:
                matched_doc = not any(tk in hay for tk in other_non_self_tokens)
            if matched_doc:
                _register_entry(fid, fn, d.id, dp.get('media_kind'))

        entries = [by_fid[fid] for fid in ordered_fids]
        entries.sort(key=lambda e: str(e.get('file_name') or ''))
        return entries

    def _check_report_needs_deep_reanalysis(
        db,
        rep_payload: dict[str, Any],
        member_sfs: list[dict[str, Any]],
        *,
        has_llm: bool,
        has_vision: bool,
    ) -> tuple[bool, int, int, str]:
        """Return `(needs_deep_reanalysis, analyzed_count, total_source_count, reason)`.
        `reason` is one of: `''` (complete), `'files_incomplete'`, `'llm_fallback'`.
        """
        total_cnt = len(member_sfs)
        analyzed_fids = {
            str(x).strip()
            for x in (rep_payload.get('analyzed_file_ids') or [])
            if str(x).strip()
        }
        if total_cnt == 0:
            return False, len(analyzed_fids), 0, ''
        covered_cnt = sum(1 for s in member_sfs if str(s.get('file_id') or '') in analyzed_fids)
        if rep_payload.get('analysis_version') != 'pdf_full_v3':
            return True, covered_cnt, total_cnt, 'files_incomplete'
        if covered_cnt < total_cnt:
            return True, covered_cnt, total_cnt, 'files_incomplete'
        if has_vision:
            for sfe in member_sfs:
                frow = db.get(Record, str(sfe.get('file_id') or ''))
                if frow and frow.kind == 'crm_file':
                    fp = frow.payload or {}
                    ext_low = str(fp.get('ext') or PurePosixPath(str(fp.get('file_name') or '')).suffix).lower()
                    ex_meth = str(fp.get('extract_method') or '').strip()
                    if ext_low in MEDIA_IMAGE_EXTENSIONS and fp.get('ocr_engine_version') != 'vision_full_v2':
                        return True, covered_cnt, total_cnt, 'files_incomplete'
                    if ext_low == '.pdf' and ex_meth in ('pdf_vision', 'pdf_ocr', 'empty', '') and fp.get('ocr_engine_version') != 'pdf_full_v2':
                        return True, covered_cnt, total_cnt, 'files_incomplete'
        if has_llm and str(rep_payload.get('ai_mode') or '') != 'llm':
            return True, covered_cnt, total_cnt, 'llm_fallback'
        return False, covered_cnt, total_cnt, ''

    def _execute_full_deep_medical_reanalysis(
        db,
        user,
        row: Record,
        cust: Record,
        *,
        extra_text: str = '',
        report_date_override: str = '',
        force_reextract: bool = False,
        progress_cb=None,
    ) -> Record:
        """Read 100% of original files for this family member via full-tile Vision LLM and regenerate the complete timeline summary."""
        def _emit(pct: int, stage: str, msg: str) -> None:
            if callable(progress_cb):
                try:
                    progress_cb(max(0, min(100, int(pct))), stage, msg)
                except Exception:
                    pass

        p = dict(row.payload or {})
        cp = cust.payload or {}
        cust_disp_name = str(cp.get('name') or cp.get('wechat_name') or '客户').strip()
        member_name_val = str(p.get('member_name') or cp.get('name') or '本人').strip()
        relation_val = str(p.get('relation') or '本人').strip()

        _emit(8, 'collecting', '正在清点该成员全部已归档的体检与病历原件…')
        member_sfs = _collect_member_medical_source_entries(db, user, cust, p)
        has_vision = bool(get_vision_llm_configs(app, db))

        file_block_entries: list[tuple[str, int, str]] = []
        detected_dates: list[str] = []
        all_fids: list[str] = []
        all_fnames: list[str] = []
        target_sfs = member_sfs[:35]
        total_sfs = max(1, len(target_sfs))

        for idx, sfe in enumerate(target_sfs, start=1):
            fid = str(sfe.get('file_id') or '').strip()
            if not fid:
                continue
            frow = db.get(Record, fid)
            if not live_record(frow, 'crm_file'):
                continue
            fp = dict(frow.payload or {})
            fname = str(sfe.get('file_name') or fp.get('file_name') or f'原件_{idx}').strip()
            ext_low = str(fp.get('ext') or PurePosixPath(fname).suffix).lower()
            is_img = ext_low in MEDIA_IMAGE_EXTENSIONS
            ex_meth_cur = str(fp.get('extract_method') or '').strip()
            is_scanned_pdf = ext_low == '.pdf' and ex_meth_cur in ('pdf_vision', 'pdf_ocr', 'empty', '')

            all_fids.append(fid)
            if fname not in all_fnames:
                all_fnames.append(fname)

            cur_txt = str(fp.get('extracted_text') or '').strip()
            if not cur_txt and sfe.get('kb_doc_id'):
                kb_fallback = db.get(Record, str(sfe.get('kb_doc_id') or ''))
                if live_record(kb_fallback, 'knowledge'):
                    ktext = str((kb_fallback.payload or {}).get('text') or '').strip()
                    for mk in ('## 图片文字识别（OCR / 视觉理解）', '## 文件内容摘录', '## 附件提取正文'):
                        if mk in ktext:
                            cur_txt = ktext.split(mk, 1)[1].strip()
                            break
            cur_ocr_ver = str(fp.get('ocr_engine_version') or '').strip()
            needs_file_ocr = (
                force_reextract
                or not cur_txt
                or 'SALAS' in cur_txt
                or (is_img and has_vision and cur_ocr_ver != 'vision_full_v2')
                or (is_scanned_pdf and has_vision and cur_ocr_ver != 'pdf_full_v2')
            )

            pct_now = 10 + int(((idx - 1) / float(total_sfs)) * 64)
            if needs_file_ocr:
                _emit(
                    pct_now,
                    'ocr',
                    f'正在深度识别第 {idx}/{len(target_sfs)} 份原件：{fname}（{"多页扫描 PDF 逐页识别" if ext_low == ".pdf" else "高清视觉全分段识别"}）…',
                )
                raw_b = _read_crm_file_raw_bytes(db, fp)
                if raw_b:
                    try:
                        ex_res = extract_attachment_text(
                            app,
                            db,
                            filename=fname,
                            raw_bytes=raw_b,
                            enable_vision=True,
                            prefer_vision=True,
                            max_chars=96000,
                            max_pdf_pages=30,
                        )
                    finally:
                        del raw_b
                        gc.collect()
                    new_txt = str(ex_res.get('text') or '').strip()
                    ex_method = str(ex_res.get('method') or '').strip()
                    # Stamp completion version even on blank/cover pages once deep Vision read ran so the report never loops forever
                    if ext_low == '.pdf':
                        ocr_ver = 'pdf_full_v2'
                    else:
                        ocr_ver = 'vision_full_v2'
                    if new_txt:
                        cur_txt = new_txt
                        cache_crm_file_extraction(
                            db,
                            fid,
                            text=new_txt,
                            method=ex_method,
                            inner_files=list(ex_res.get('inner_files') or []),
                            ocr_engine_version=ocr_ver,
                        )
                        kb_id = str(sfe.get('kb_doc_id') or '').strip()
                        if kb_id:
                            kb_r = db.get(Record, kb_id)
                            if live_record(kb_r, 'knowledge'):
                                kp = dict(kb_r.payload or {})
                                old_doc_txt = str(kp.get('text') or '')
                                marker = '## 图片文字识别（OCR / 视觉理解）'
                                if marker in old_doc_txt:
                                    prefix = old_doc_txt.split(marker)[0]
                                    kp['text'] = f'{prefix}{marker}\n{new_txt}'.strip()
                                else:
                                    marker_doc = '## 文件内容摘录' if '## 文件内容摘录' in old_doc_txt else '## 附件提取正文'
                                    if marker_doc in old_doc_txt:
                                        prefix = old_doc_txt.split(marker_doc)[0]
                                        kp['text'] = f'{prefix}{marker_doc}\n{new_txt}'.strip()
                                    else:
                                        kp['text'] = f'{old_doc_txt}\n\n{marker}\n{new_txt}'.strip() if old_doc_txt else new_txt
                                kp['extract_method'] = ex_method or 'vision_llm'
                                kp['has_extracted_text'] = True
                                kp['extracted_excerpt'] = new_txt[:1500]
                                kb_r.payload = kp
                                kb_r.updated_at = now()
                    else:
                        cache_crm_file_extraction(
                            db,
                            fid,
                            text=cur_txt,
                            method=ex_method or ex_meth_cur or 'empty',
                            inner_files=list(ex_res.get('inner_files') or []),
                            ocr_engine_version=ocr_ver,
                        )
            else:
                _emit(pct_now, 'cache_hit', f'已核对第 {idx}/{len(target_sfs)} 份原件：{fname}（复用已验证高清识别文本）')

            f_date = infer_report_date_from_text_or_filename(cur_txt, [fname])
            if f_date:
                detected_dates.append(f_date)
            eff_f_date = f_date or str(p.get('report_date') or business_today())
            if cur_txt:
                block_txt = f'--- 检查记录（{eff_f_date}｜第 {idx}/{len(target_sfs)} 份原件：{fname}）---\n{cur_txt}'
            else:
                block_txt = f'--- 检查记录（{eff_f_date}｜第 {idx}/{len(target_sfs)} 份原件：{fname}）---\n（该原件未提取到清晰可读文字）'
            file_block_entries.append((eff_f_date, idx, block_txt))

        # Preserve any user-pasted manual medical notes / prior follow-up supplement notes stored in `manual_notes` or `raw_text`
        manual_notes: list[dict[str, str]] = [
            n for n in (p.get('manual_notes') or [])
            if isinstance(n, dict) and str(n.get('text') or '').strip()
        ]
        if not manual_notes:
            prev_raw_str = str(p.get('raw_text') or '').strip()
            if prev_raw_str:
                for m_blk in re.finditer(
                    r'^---\s*检查记录[（(](20\d{2}-\d{2}-\d{2})[｜|]([^)）]*(?:补充复查记录|录入资料)[^)）]*)[)）]\s*---\n([\s\S]*?)(?=\n---\s*检查记录[（(]|\Z)',
                    prev_raw_str,
                    flags=re.M,
                ):
                    m_dt, m_lbl, m_body = m_blk.group(1), m_blk.group(2).strip(), m_blk.group(3).strip()
                    if m_body:
                        manual_notes.append({'date': m_dt, 'label': m_lbl, 'text': m_body})
        for mn_idx, mn in enumerate(manual_notes, start=1):
            mn_dt = str(mn.get('date') or infer_report_date_from_text_or_filename(mn.get('text') or '', []) or business_today())
            mn_lbl = str(mn.get('label') or f'{mn_dt} 手工录入/复查记录').strip()
            detected_dates.append(mn_dt)
            file_block_entries.append((mn_dt, 1000 + mn_idx, f'--- 检查记录（{mn_dt}｜{mn_lbl}）---\n{str(mn.get("text") or "").strip()}'))

        file_block_entries.sort(key=lambda item: (item[0], item[1]))
        file_blocks = [item[2] for item in file_block_entries]
        base_prev_raw = '\n\n'.join(file_blocks).strip() if file_blocks else str(p.get('raw_text') or '').strip()
        prev_dt = max(detected_dates) if detected_dates else str(p.get('report_date') or business_today())
        if base_prev_raw and not base_prev_raw.startswith('--- 检查记录（'):
            base_src = '、'.join(all_fnames[:2]) or f'{prev_dt} 体检资料'
            base_prev_raw = f'--- 检查记录（{prev_dt}｜{base_src}）---\n{base_prev_raw}'

        eff_refresh_date = (
            report_date_override.strip()
            or (infer_report_date_from_text_or_filename(extra_text, []) if extra_text else '')
            or prev_dt
        )
        if extra_text:
            manual_notes.append({'date': eff_refresh_date, 'label': f'{eff_refresh_date} 补充复查记录', 'text': extra_text})
        merged_raw = base_prev_raw + (
            f'\n\n--- 检查记录（{eff_refresh_date}｜{eff_refresh_date} 补充复查记录）---\n{extra_text}'
            if extra_text
            else ''
        )

        prev_other_rows = [
            r for r in visible_crm(db, user, 'crm_medical_report')
            if r.id != row.id
            and (r.payload or {}).get('customer_id') == cust.id
            and is_same_family_member_report(
                r.payload or {},
                member_id=p.get('member_id'),
                member_name=member_name_val,
                relation=relation_val,
                customer_name=cust_disp_name,
            )
        ]
        prev_other_reports = [dict(r.payload or {}) for r in prev_other_rows]

        _emit(78, 'synthesizing', f'正在综合全部 {len(all_fids) or len(target_sfs)} 份原件（覆盖全部年份与住院/体检记录）生成异常时间线总结…')
        ai_res = summarize_medical_report(
            app,
            db,
            customer_name=cust_disp_name,
            member_name=member_name_val,
            relation=relation_val,
            report_date=eff_refresh_date,
            report_text=merged_raw,
            previous_summary='' if file_blocks else str(p.get('ai_summary') or ''),
            source_files=all_fnames or list(p.get('file_names') or []),
            source_file_entries=member_sfs,
            history_entries=prev_other_reports[:8],
            allow_llm=True,
        )
        eff_examinee = str(ai_res.get('examinee_name') or '').strip()
        if not eff_examinee:
            eff_examinee, _ = _resolve_or_probe_member_examinee_name(
                db,
                cust,
                {**p, 'raw_text': merged_raw},
                member_sfs,
                allow_vision_probe=bool(has_vision and not os.environ.get('PYTEST_CURRENT_TEST')),
            )
        member_name_val, relation_val, synced_mid = sync_family_member_real_name(
            db,
            cust,
            member_id=p.get('member_id'),
            current_member_name=str(ai_res.get('member_name') or member_name_val),
            relation=relation_val,
            examinee_name=eff_examinee,
        )
        if eff_examinee:
            up_td, up_md = normalize_or_upgrade_medical_timeline(
                {
                    **p,
                    'member_name': member_name_val,
                    'examinee_name': eff_examinee,
                    'relation': relation_val,
                    'file_names': all_fnames or list(p.get('file_names') or []),
                    'source_files': member_sfs,
                    'timeline_data': ai_res.get('timeline_data'),
                },
                customer_name=cust_disp_name,
                extra_source_files=member_sfs,
                examinee_name=eff_examinee,
            )
            ai_res['timeline_data'] = up_td
            ai_res['ai_summary'] = up_md

        for dup_r in prev_other_rows:
            if can_record(db, user, dup_r, write=True):
                mark_deleted(dup_r, user.id)

        wechat_name = cp.get('wechat_name') or cp.get('name') or '微信客户'
        med_extra: dict[str, Any] = {
            'file_category': 'medical',
            'file_category_label': '体检与医疗',
            'sender_role': 'customer',
            'sender_label': '体检异常时间线总结',
            'sent_at': eff_refresh_date,
        }
        kb_doc, _ = upsert_customer_kb_doc(
            db,
            user,
            wechat_name=wechat_name,
            doc_title=f'{wechat_name}-体检异常时间线-{member_name_val}',
            doc_path=f'体检报告总结_{member_name_val}.md',
            text=ai_res['ai_summary'],
            status='verified',
            crm_customer_id=cust.id,
            crm_doc_type='medical_report',
            extra_meta=med_extra,
        )

        std_headline = str((ai_res.get('timeline_data') or {}).get('headline') or p.get('title') or f'{member_name_val}｜异常问题时间线总结')
        row.payload = {
            **p,
            'member_id': synced_mid or p.get('member_id'),
            'member_name': member_name_val,
            'examinee_name': eff_examinee or p.get('examinee_name') or '',
            'examinee_name_probed_v1': True if eff_examinee else bool(p.get('examinee_name_probed_v1')),
            'relation': relation_val,
            'report_date': max(str(p.get('report_date') or ''), eff_refresh_date),
            'title': std_headline,
            'raw_text': merged_raw[:180000],
            'manual_notes': manual_notes,
            'file_id': all_fids[0] if all_fids else p.get('file_id'),
            'file_name': all_fnames[0] if all_fnames else p.get('file_name'),
            'file_ids': all_fids or list(p.get('file_ids') or []),
            'file_names': all_fnames or list(p.get('file_names') or []),
            'source_files': member_sfs or list(p.get('source_files') or []),
            'total_files_count': len(all_fids) or int(p.get('total_files_count') or 0),
            'analyzed_file_ids': all_fids,
            'analyzed_files_count': len(all_fids),
            'total_source_files_count': len(member_sfs),
            'analysis_version': 'pdf_full_v3',
            'timeline_data': ai_res.get('timeline_data'),
            'ai_summary': ai_res['ai_summary'],
            'abnormal_items': ai_res['abnormal_items'],
            'underwriting_notes': ai_res['underwriting_notes'],
            'follow_up_checks': ai_res['follow_up_checks'],
            'ai_mode': ai_res['ai_mode'],
            'kb_doc_id': kb_doc.id,
            'updated_count': int(p.get('updated_count') or 1) + (1 if extra_text else 0),
        }
        row.updated_at = now()
        db.flush()
        _emit(95, 'saving', '正在归档至客户知识库并同步家庭成员异常备注…')
        _sync_member_health_notes(
            db,
            cust,
            member_id=p.get('member_id'),
            member_name=member_name_val,
            relation=relation_val,
            abnormal_items=ai_res.get('abnormal_items') or [],
            report_date=eff_refresh_date,
        )
        _emit(100, 'done', f'已完成全部 {len(all_fids) or len(target_sfs)} 份原件的深度解读与时间线更新')
        return row

    def _spawn_bg_deep_medical_reanalysis(report_id: str, actor_user_id: str) -> bool:
        """Launch a single deduplicated background worker to re-OCR and re-summarize all member files."""
        with deep_med_lock:
            if report_id in deep_med_jobs:
                return False
            deep_med_jobs.add(report_id)

        def _worker() -> None:
            try:
                session_factory = getattr(app.state, 'Session', None)
                if session_factory is None:
                    return
                with session_factory() as bg_db:
                    bg_user = bg_db.get(User, actor_user_id)
                    bg_row = bg_db.get(Record, report_id)
                    if not bg_user or not live_record(bg_row, 'crm_medical_report'):
                        return
                    cust_id = str((bg_row.payload or {}).get('customer_id') or '').strip()
                    bg_cust = bg_db.get(Record, cust_id) if cust_id else None
                    if not live_record(bg_cust, 'crm_customer'):
                        return
                    _execute_full_deep_medical_reanalysis(
                        bg_db,
                        bg_user,
                        bg_row,
                        bg_cust,
                        force_reextract=False,
                    )
                    bg_db.commit()
            except Exception:
                pass
            finally:
                with deep_med_lock:
                    deep_med_jobs.discard(report_id)

        threading.Thread(target=_worker, daemon=True, name=f'crm-deep-med-{report_id[:8]}').start()
        return True

    def _start_async_daily_sync_job(
        *,
        user_id: str,
        convs: list[dict[str, Any]],
        ignored: list[dict[str, str]],
        channel: str,
        since_date: str,
        contact_filter: str,
        required_tags: list[str] | None = None,
        strict_tag_only: bool = False,
        force: bool,
    ) -> dict[str, Any]:
        job_id = uid()
        started_ts = time.time()
        job_state: dict[str, Any] = {
            'job_id': job_id,
            'owner_id': user_id,
            'status': 'running',
            'percent': 8,
            'target_percent': 15,
            'stage': 'queued',
            'message': f'已读取 {len(convs)} 位客户聊天文件，正在启动 AI 想法与意图分析…',
            'current_customer': '',
            'current_index': 0,
            'total_customers': len(convs),
            'completed_customers': 0,
            'days_processed': 0,
            'started_ts': started_ts,
            'finished_ts': None,
            'result': None,
            'error': None,
        }
        with sync_jobs_lock:
            if len(sync_jobs) > 80:
                oldest = sorted(sync_jobs.values(), key=lambda j: j.get('started_ts', 0))[:20]
                for item in oldest:
                    sync_jobs.pop(str(item.get('job_id')), None)
            sync_jobs[job_id] = job_state

        def _on_progress(p: dict[str, Any]) -> None:
            with sync_jobs_lock:
                cur = sync_jobs.get(job_id)
                if not cur:
                    return
                cur['percent'] = max(int(cur.get('percent') or 0), min(100, int(p.get('percent') or 0)))
                cur['target_percent'] = max(cur['percent'], min(100, int(p.get('target_percent') or cur['percent'])))
                for key in ('stage', 'message', 'current_customer', 'current_index', 'total_customers', 'completed_customers', 'days_processed'):
                    if key in p:
                        cur[key] = p[key]

        def _worker() -> None:
            try:
                with app.state.Session() as bg_db:
                    bg_user = bg_db.get(User, user_id)
                    if not bg_user:
                        raise RuntimeError('当前登录用户不存在或会话已失效')
                    res = ingest_wechat_daily_to_followups(
                        app,
                        bg_db,
                        bg_user,
                        convs,
                        channel=channel,
                        since_date=since_date,
                        contact_filter=contact_filter,
                        required_tags=required_tags,
                        strict_tag_only=strict_tag_only,
                        force=force,
                        audit_fn=audit,
                        progress_cb=_on_progress,
                    )
                    res['ignored'] = ignored[:30]
                    bg_cfg = get_sync_config_row(bg_db, bg_user)
                    bg_cfg.payload = {
                        **(bg_cfg.payload or {}),
                        'last_auto_sync_status': 'succeeded',
                        'last_auto_sync_error': '',
                        'last_auto_sync_summary': (
                            f"同步客户 {res.get('customers_synced', 0)} 位 · 新增跟进 {res.get('days_created', 0)} 天 / 更新 {res.get('days_updated', 0)} 天 · 归档 {res.get('kb_docs_written', 0)} 份资料"
                        ),
                        'last_auto_sync_at': now(),
                    }
                    bg_cfg.updated_at = now()
                    bg_db.commit()
                with sync_jobs_lock:
                    cur = sync_jobs.get(job_id)
                    if cur:
                        cur['status'] = 'succeeded'
                        cur['percent'] = 100
                        cur['target_percent'] = 100
                        cur['stage'] = 'done'
                        cur['finished_ts'] = time.time()
                        cur['result'] = res
            except Exception as exc:
                try:
                    with app.state.Session() as err_db:
                        err_user = err_db.get(User, user_id)
                        if err_user:
                            err_cfg = get_sync_config_row(err_db, err_user)
                            err_cfg.payload = {
                                **(err_cfg.payload or {}),
                                'last_auto_sync_status': 'failed',
                                'last_auto_sync_error': str(exc)[:500],
                                'last_auto_sync_at': now(),
                            }
                            err_cfg.updated_at = now()
                            err_db.commit()
                except Exception:
                    pass
                with sync_jobs_lock:
                    cur = sync_jobs.get(job_id)
                    if cur:
                        cur['status'] = 'failed'
                        cur['stage'] = 'failed'
                        cur['finished_ts'] = time.time()
                        cur['error'] = str(exc)[:400]
                        cur['message'] = f'同步异常：{str(exc)[:200]}'

        threading.Thread(target=_worker, daemon=True, name=f'crm-daily-sync-{job_id[:8]}').start()
        return {
            'ok': True,
            'async_job': True,
            'job_id': job_id,
            'status': 'running',
            'percent': 8,
            'target_percent': 15,
            'total_customers': len(convs),
            'message': job_state['message'],
        }

    def _auth_cookie_or_sync_token(request: Request, db):
        token = (
            request.headers.get('x-crm-sync-token')
            or request.headers.get('X-CRM-Sync-Token')
            or request.query_params.get('token')
            or ''
        ).strip()
        if not token:
            auth_hdr = (request.headers.get('authorization') or request.headers.get('Authorization') or '').strip()
            if auth_hdr.lower().startswith('bearer ') and auth_hdr[7:].strip().startswith('crmwx_'):
                token = auth_hdr[7:].strip()
        if token:
            user = resolve_user_by_sync_token(db, token)
            if not user:
                raise HTTPException(401, '无效或已失效的 CRM 微信同步密钥（X-CRM-Sync-Token）')
            if not has_feature(db, user, 'crm-wechat-sync'):
                raise HTTPException(403, '该账号未获授权使用微信同步功能')
            return user, 'token'
        return authenticated_user(request, db), 'cookie'

    @app.get('/api/crm/meta')
    def crm_meta(user=Depends(current)):
        return {
            'follow_levels': list(FOLLOW_LEVELS),
            'follow_grades': list(FOLLOW_GRADE_OPTIONS),
            'customer_types': list(CUSTOMER_TYPES),
            'proposal_needs': list(PROPOSAL_NEEDS),
            'sources': list(CUSTOMER_SOURCES),
            'deal_statuses': list(DEAL_STATUSES),
            'policy_categories': list(POLICY_CATEGORIES),
        }

    @app.get('/api/crm/overview')
    def crm_overview(user=Depends(current), db=Depends(get_db)):
        summary = get_crm_dashboard_summary(db, user)
        recent_runs = [as_record(r) for r in visible_crm(db, user, 'crm_wechat_sync_run')[:8]]
        cfg = public_sync_config(get_sync_config_row(db, user))
        return {
            **summary,
            'recent_sync_runs': recent_runs,
            'sync_status': {
                'has_sync_token': cfg['has_sync_token'],
                'local_export_dir': cfg.get('local_export_dir') or '',
                'last_sync_at': cfg.get('last_sync_at'),
                'filter_mode': cfg.get('filter_mode') or 'ai_business',
            },
        }

    @app.get('/api/crm/analytics')
    def crm_analytics(
        period: str = 'month',
        span: int | None = None,
        offset: int = 0,
        user=Depends(current),
        db=Depends(get_db),
    ):
        return build_crm_analytics(db, user, period=period, span=span, offset=offset)

    # --- Customers CRUD & 360 Detail ---
    @app.get('/api/crm/customers')
    def list_customers(
        q: str = '',
        source: str = '',
        customer_type: str = '',
        follow_level: str = '',
        proposal_need: str = '',
        deal_status: str = '',
        user=Depends(current),
        db=Depends(get_db),
    ):
        customers = visible_crm(db, user, 'crm_customer')
        followups = visible_crm(db, user, 'crm_followup')
        policies = visible_crm(db, user, 'crm_policy')
        reports = visible_crm(db, user, 'crm_medical_report')
        proposals = visible_crm(db, user, 'crm_proposal')

        fu_counts: dict[str, int] = {}
        for r in followups:
            fp_cnt = r.payload or {}
            if fp_cnt.get('chitchat_filtered'):
                continue
            cid = fp_cnt.get('customer_id')
            if cid:
                fu_counts[cid] = fu_counts.get(cid, 0) + 1
        pol_counts: dict[str, int] = {}
        for r in policies:
            cid = (r.payload or {}).get('customer_id')
            if cid:
                pol_counts[cid] = pol_counts.get(cid, 0) + 1
        rep_counts: dict[str, int] = {}
        for r in reports:
            cid = (r.payload or {}).get('customer_id')
            if cid:
                rep_counts[cid] = rep_counts.get(cid, 0) + 1
        prop_counts: dict[str, int] = {}
        for r in proposals:
            cid = (r.payload or {}).get('customer_id')
            if cid:
                prop_counts[cid] = prop_counts.get(cid, 0) + 1

        q_low = q.strip().lower()
        wanted_grade = normalize_follow_grade(follow_level) if follow_level else ''
        owner_names: dict[str, str] = {}
        for row in customers:
            oid = row.owner_id or ''
            if oid and oid not in owner_names:
                ou = db.get(User, oid)
                owner_names[oid] = (ou.name or ou.username) if ou else ''
        out = []
        for row in customers:
            p = row.payload or {}
            if source and p.get('source') != source:
                continue
            if customer_type and (p.get('customer_type') or '新客户') != customer_type:
                continue
            if follow_level:
                row_lvl = str(p.get('follow_level') or '')
                if row_lvl != follow_level and (not wanted_grade or normalize_follow_grade(row_lvl) != wanted_grade):
                    continue
            if proposal_need and (p.get('proposal_need') or '没聊到方案') != proposal_need:
                continue
            if deal_status and p.get('deal_status') != deal_status:
                continue
            if q_low:
                hay = ' '.join([
                    str(p.get('name') or ''),
                    str(p.get('wechat_name') or ''),
                    str(p.get('wechat_remark') or ''),
                    str(p.get('phone') or ''),
                    str(p.get('customer_type') or ''),
                    str(p.get('summary') or ''),
                    str(p.get('communication_notes') or ''),
                    ' '.join(p.get('wechat_tags') or []),
                ]).lower()
                if q_low not in hay:
                    continue
            out.append({
                **as_record(row),
                'read_only': not can_record(db, user, row, write=True),
                'is_own': row.owner_id == user.id,
                'owner_name': owner_names.get(row.owner_id or '', ''),
                'followup_count': fu_counts.get(row.id, 0),
                'policy_count': pol_counts.get(row.id, 0),
                'medical_report_count': rep_counts.get(row.id, 0),
                'proposal_count': prop_counts.get(row.id, 0),
                'family_count': len(p.get('family_members') or []),
            })
        return out

    @app.get('/api/crm/customers/import-template')
    def download_customer_import_template(user=Depends(current)):
        from urllib.parse import quote

        xlsx_bytes = build_customer_import_template_xlsx()
        fname = f'CRM客户资料导入模板_{business_today()}.xlsx'
        quoted = quote(fname, safe='')
        return Response(
            content=xlsx_bytes,
            media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            headers={
                'Content-Disposition': f"attachment; filename=\"crm-customers-template.xlsx\"; filename*=UTF-8''{quoted}",
            },
        )

    @app.post('/api/crm/customers/import-template')
    async def post_import_customers_template(
        file: UploadFile = File(...),
        duplicate_strategy: str = Form('skip_warn'),
        user=Depends(current),
        db=Depends(get_db),
    ):
        raw = await file.read()
        return import_customers_from_template_bytes(
            db,
            user,
            filename=file.filename or 'customers.xlsx',
            raw_bytes=raw,
            duplicate_strategy=duplicate_strategy,
            audit_fn=audit,
        )

    @app.post('/api/crm/customers/sync-local-files')
    def post_sync_local_customer_files(data: dict, user=Depends(current), db=Depends(get_db)):
        import base64

        dir_path = str(data.get('dir_path') or '').strip()
        customer_id = str(data.get('customer_id') or '').strip()
        raw_vfiles = data.get('files')
        vfiles: list[tuple[str, bytes]] | None = None
        if isinstance(raw_vfiles, list) and raw_vfiles:
            vfiles = []
            for item in raw_vfiles[:120]:
                if not isinstance(item, dict):
                    continue
                rp = str(item.get('rel_path') or item.get('path') or item.get('name') or '').strip()
                b64 = item.get('content_b64')
                txt = item.get('text')
                if b64:
                    try:
                        vfiles.append((rp, base64.b64decode(b64)))
                    except Exception:
                        continue
                elif isinstance(txt, str):
                    vfiles.append((rp, txt.encode('utf-8')))
        return smart_sync_local_files_to_customer_kb(
            app,
            db,
            user,
            dir_path=dir_path,
            virtual_files=vfiles,
            customer_id=customer_id,
            dir_label=str(data.get('dir_label') or dir_path),
            audit_fn=audit,
        )

    @app.post('/api/crm/customers/sync-local-files-upload')
    async def post_sync_local_customer_files_upload(
        files: list[UploadFile] = File(...),
        rel_paths: list[str] = Form(default=[]),
        customer_id: str = Form(''),
        dir_label: str = Form(''),
        user=Depends(current),
        db=Depends(get_db),
    ):
        vfiles: list[tuple[str, bytes]] = []
        for idx, up in enumerate(files[:120]):
            raw = await up.read()
            if not raw:
                continue
            rp = (rel_paths[idx] if idx < len(rel_paths) and rel_paths[idx] else (up.filename or f'file_{idx}'))
            vfiles.append((rp, raw))
        return smart_sync_local_files_to_customer_kb(
            app,
            db,
            user,
            virtual_files=vfiles,
            customer_id=customer_id.strip(),
            dir_label=dir_label.strip() or '本地所选文件夹',
            audit_fn=audit,
        )

    @app.post('/api/crm/customers/upgrade-followups')
    def post_upgrade_customers_followups(data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        body = data if isinstance(data, dict) else {}
        force = bool(body.get('force', False))
        limit = max(1, min(500, int(body.get('limit') or 200)))
        return upgrade_existing_customers_followups(
            app,
            db,
            user,
            force=force,
            limit=limit,
            commit_each=True,
            audit_fn=audit,
        )

    @app.post('/api/crm/customers')
    def post_customer(data: dict, user=Depends(current), db=Depends(get_db)):
        req_name = str(data.get('name') or data.get('wechat_name') or '').strip()
        req_wname = str(data.get('wechat_name') or req_name).strip()
        if req_name and not bool(data.get('allow_duplicate', False)):
            dups = find_duplicate_name_customers(db, user, req_name, req_wname)
            if dups:
                dup_row = dups[0]
                dp = dup_row.payload or {}
                dup_label = str(dp.get('name') or dp.get('wechat_name') or req_name)
                raise HTTPException(
                    status_code=409,
                    detail=f'系统中已存在完全同名客户「{dup_label}」（来源：{dp.get("source") or "未设置"}），请确认是否仍要重复添加',
                    headers={'X-Duplicate-Customer-Id': dup_row.id},
                )
        row = create_customer(db, user, data)
        audit(db, user, '新建CRM客户档案', row.id)
        return as_record(row)

    @app.get('/api/crm/customers/{customer_id}')
    def get_customer_detail(customer_id: str, user=Depends(current), db=Depends(get_db)):
        cust = require_crm_row(db, user, customer_id, 'crm_customer')
        all_cust_followups = [
            r for r in visible_crm(db, user, 'crm_followup')
            if (r.payload or {}).get('customer_id') == customer_id
        ]
        filtered_chitchat_count = sum(1 for r in all_cust_followups if bool((r.payload or {}).get('chitchat_filtered')))
        followups = [
            as_record(r) for r in all_cust_followups
            if not bool((r.payload or {}).get('chitchat_filtered'))
        ]
        followups.sort(key=lambda x: (x.get('contact_date') or '', x.get('created_at') or ''), reverse=True)
        cust_writable = can_record(db, user, cust, write=True)
        cust_disp_nm = str((cust.payload or {}).get('name') or (cust.payload or {}).get('wechat_name') or '客户')
        for idx, fu_item in enumerate(followups):
            fu_item['can_edit'] = bool(idx == 0 and cust_writable)
            cur_sum = str(fu_item.get('summary') or '').strip()
            if cur_sum and is_raw_chat_markdown_summary(cur_sum):
                fu_item['summary'] = sanitize_followup_summary_pii(
                    synthesize_clean_followup_summary(
                        str(fu_item.get('raw_content') or cur_sum),
                        wechat_name=cust_disp_nm,
                        message_count=int(fu_item.get('message_count') or 0),
                    )
                )
            elif fu_item.get('record_type') in ('wechat_daily', 'wechat_ai'):
                if cur_sum:
                    fu_item['summary'] = sanitize_followup_summary_pii(cur_sum) or cur_sum
                if fu_item.get('next_action'):
                    fu_item['next_action'] = sanitize_followup_summary_pii(str(fu_item.get('next_action') or ''))
        raw_report_rows = [
            r for r in visible_crm(db, user, 'crm_medical_report')
            if (r.payload or {}).get('customer_id') == customer_id
        ]
        # Ensure one unified timeline document per family member (consolidate legacy multi-upload rows cleanly)
        cust_name_for_med = str((cust.payload or {}).get('name') or (cust.payload or {}).get('wechat_name') or '客户')
        grouped_med_rows: list[list[Record]] = []
        for r_med in raw_report_rows:
            rp_med = r_med.payload or {}
            placed = False
            for grp in grouped_med_rows:
                gp0 = grp[0].payload or {}
                if is_same_family_member_report(
                    gp0,
                    member_id=rp_med.get('member_id'),
                    member_name=str(rp_med.get('member_name') or ''),
                    relation=str(rp_med.get('relation') or '本人'),
                    customer_name=cust_name_for_med,
                ):
                    grp.append(r_med)
                    placed = True
                    break
            if not placed:
                grouped_med_rows.append([r_med])

        has_llm_cfg = bool(get_llm_config(app, db))
        has_vision_cfg = bool(get_vision_llm_configs(app, db))
        in_pytest_env = bool(os.environ.get('PYTEST_CURRENT_TEST'))
        reports = []
        for grp in grouped_med_rows:
            # Filter out old false-positive policy zip rows (`解压自 本人保单`) if actual medical rows exist in the same group
            real_med_grp = [
                gr for gr in grp
                if '保单' not in str((gr.payload or {}).get('source_zip_name') or '')
                and '保单' not in str((gr.payload or {}).get('file_name') or '')
            ]
            if real_med_grp and len(real_med_grp) < len(grp):
                stale_pol_rows = [gr for gr in grp if gr not in real_med_grp]
                if cust_writable:
                    for sr in stale_pol_rows:
                        if can_record(db, user, sr, write=True):
                            mark_deleted(sr, user.id)
                    db.flush()
                grp = real_med_grp

            primary_r = grp[0]
            pp = dict(primary_r.payload or {})
            existing_td = pp.get('timeline_data')
            needs_merge = len(grp) > 1 or not isinstance(existing_td, dict)
            needs_pdf_v2 = not isinstance(existing_td, dict) or existing_td.get('format_version') != 'pdf_v2'

            if needs_merge:
                grp_chron = sorted(grp, key=lambda x: (str((x.payload or {}).get('report_date') or ''), x.created_at or ''))
                merged_fids: list[str] = []
                merged_fnames: list[str] = []
                merged_sfs: list[dict[str, Any]] = []
                raw_chunks: list[str] = []
                total_ver = 0
                latest_dt = ''
                for gr in grp_chron:
                    gp = gr.payload or {}
                    gdt = str(gp.get('report_date') or business_today())
                    latest_dt = max(latest_dt, gdt)
                    total_ver += max(1, int(gp.get('updated_count') or 1))
                    for fid in (gp.get('file_ids') or ([gp['file_id']] if gp.get('file_id') else [])):
                        if fid and str(fid) not in merged_fids:
                            merged_fids.append(str(fid))
                    g_names = list(gp.get('file_names') or ([gp['file_name']] if gp.get('file_name') else []))
                    for fn in g_names:
                        if fn and str(fn) not in merged_fnames:
                            merged_fnames.append(str(fn))
                    for sf in (gp.get('source_files') or []):
                        if isinstance(sf, dict) and sf not in merged_sfs:
                            merged_sfs.append(sf)
                    g_raw = str(gp.get('raw_text') or '').strip()
                    if g_raw:
                        src_hint = '、'.join(str(x) for x in g_names[:2] if x) or f'{gdt} 体检资料'
                        raw_chunks.append(f'--- 检查记录（{gdt}｜{src_hint}）---\n{g_raw}')
                merged_raw_txt = '\n\n'.join(raw_chunks) or str(pp.get('ai_summary') or '')
                fast_res = summarize_medical_report(
                    app,
                    db,
                    customer_name=cust_name_for_med,
                    member_name=str(pp.get('member_name') or '本人'),
                    relation=str(pp.get('relation') or '本人'),
                    report_date=latest_dt or str(pp.get('report_date') or business_today()),
                    report_text=merged_raw_txt,
                    source_files=merged_fnames,
                    source_file_entries=merged_sfs,
                    allow_llm=False,
                )
                new_p = {
                    **pp,
                    'report_date': latest_dt or pp.get('report_date'),
                    'title': fast_res['timeline_data']['headline'],
                    'raw_text': merged_raw_txt[:180000],
                    'file_id': merged_fids[0] if merged_fids else pp.get('file_id'),
                    'file_name': merged_fnames[0] if merged_fnames else pp.get('file_name'),
                    'file_ids': merged_fids,
                    'file_names': merged_fnames,
                    'source_files': merged_sfs or pp.get('source_files') or [],
                    'timeline_data': fast_res['timeline_data'],
                    'ai_summary': fast_res['ai_summary'],
                    'abnormal_items': fast_res['abnormal_items'] or pp.get('abnormal_items') or [],
                    'ai_mode': fast_res['ai_mode'],
                    'updated_count': total_ver if len(grp) > 1 else max(1, int(pp.get('updated_count') or 1)),
                }
                if cust_writable:
                    primary_r.payload = new_p
                    primary_r.updated_at = now()
                    for extra_r in grp[1:]:
                        if can_record(db, user, extra_r, write=True):
                            mark_deleted(extra_r, user.id)
                    db.flush()
                    rep_dict = as_record(primary_r)
                    eff_payload = new_p
                else:
                    rep_dict = {**as_record(primary_r), **new_p}
                    eff_payload = new_p
            elif needs_pdf_v2:
                up_td, up_md = normalize_or_upgrade_medical_timeline(pp, customer_name=cust_name_for_med)
                new_p = {**pp, 'title': up_td['headline'], 'timeline_data': up_td, 'ai_summary': up_md}
                if cust_writable:
                    primary_r.payload = new_p
                    primary_r.updated_at = now()
                    db.flush()
                    rep_dict = as_record(primary_r)
                    eff_payload = new_p
                else:
                    rep_dict = {**as_record(primary_r), **new_p}
                    eff_payload = new_p
            else:
                rep_dict = as_record(primary_r)
                eff_payload = pp

            member_sfs = _collect_member_medical_source_entries(db, user, cust, eff_payload)

            # Auto-sync examinee's real person name from the checkup report onto BOTH the family member card
            # (`母亲` -> real name) AND the report titles / body appellations!
            cur_rep_member = str(eff_payload.get('member_name') or '').strip()
            cur_rep_rel = str(eff_payload.get('relation') or '本人').strip()
            real_ex_name, did_probe_ex = _resolve_or_probe_member_examinee_name(
                db,
                cust,
                eff_payload,
                member_sfs,
                allow_vision_probe=bool(
                    cust_writable
                    and has_vision_cfg
                    and not in_pytest_env
                    and (is_generic_member_name(cur_rep_member) or cur_rep_rel == '本人')
                ),
            )
            if real_ex_name or did_probe_ex:
                synced_nm, synced_rel, synced_mid = sync_family_member_real_name(
                    db,
                    cust,
                    member_id=eff_payload.get('member_id'),
                    current_member_name=cur_rep_member,
                    relation=cur_rep_rel,
                    examinee_name=real_ex_name,
                )
                cur_td_obj = eff_payload.get('timeline_data') if isinstance(eff_payload.get('timeline_data'), dict) else {}
                expected_doc_title = f'{real_ex_name}的异常分析总结' if real_ex_name else ''
                expected_headline = f'{real_ex_name}｜异常问题时间线总结' if real_ex_name else ''
                needs_name_rewrite = bool(
                    (real_ex_name and (
                        eff_payload.get('examinee_name') != real_ex_name
                        or eff_payload.get('member_name') != synced_nm
                        or cur_td_obj.get('doc_title') != expected_doc_title
                        or cur_td_obj.get('headline') != expected_headline
                        or cur_td_obj.get('person_label') != real_ex_name
                    ))
                    or (did_probe_ex and not eff_payload.get('examinee_name_probed_v1'))
                )
                if needs_name_rewrite:
                    patched_p = {
                        **eff_payload,
                        'member_id': synced_mid or eff_payload.get('member_id'),
                        'member_name': synced_nm,
                        'relation': synced_rel,
                        'examinee_name': real_ex_name or eff_payload.get('examinee_name') or '',
                        'examinee_name_probed_v1': True if (did_probe_ex or real_ex_name) else bool(eff_payload.get('examinee_name_probed_v1')),
                    }
                    if real_ex_name:
                        up_td_nm, up_md_nm = normalize_or_upgrade_medical_timeline(
                            patched_p,
                            customer_name=cust_name_for_med,
                            extra_source_files=member_sfs,
                            examinee_name=real_ex_name,
                        )
                        patched_p['title'] = up_td_nm['headline']
                        patched_p['timeline_data'] = up_td_nm
                        patched_p['ai_summary'] = up_md_nm
                        kb_sum_id = str(patched_p.get('kb_doc_id') or '').strip()
                        if kb_sum_id and cust_writable:
                            kb_sum_r = db.get(Record, kb_sum_id)
                            if live_record(kb_sum_r, 'knowledge'):
                                ksp = dict(kb_sum_r.payload or {})
                                ksp['text'] = up_md_nm
                                w_nm = str((cust.payload or {}).get('wechat_name') or cust_name_for_med).strip()
                                ksp['title'] = f'{w_nm}-体检异常时间线-{synced_nm}'
                                kb_sum_r.payload = ksp
                                kb_sum_r.updated_at = now()
                    eff_payload = patched_p
                    if cust_writable:
                        primary_r.payload = patched_p
                        primary_r.updated_at = now()
                        db.flush()
                        rep_dict = as_record(primary_r)
                    else:
                        rep_dict = {**rep_dict, **patched_p}
            elif not is_generic_member_name(cur_rep_member):
                # Even if examinee_name wasn't stored separately, if user manually edited member_name on the family card
                # (e.g. edited `母亲` -> `张秀兰`), keep report titles in sync with the member's real name!
                for fm in (cust.payload or {}).get('family_members') or []:
                    if eff_payload.get('member_id') and fm.get('id') == eff_payload.get('member_id'):
                        fm_nm = validate_examinee_name(str(fm.get('name') or ''))
                        if fm_nm and fm_nm != cur_rep_member:
                            up_td_fm, up_md_fm = normalize_or_upgrade_medical_timeline(
                                {**eff_payload, 'member_name': fm_nm, 'examinee_name': fm_nm},
                                customer_name=cust_name_for_med,
                                extra_source_files=member_sfs,
                                examinee_name=fm_nm,
                            )
                            eff_payload = {
                                **eff_payload,
                                'member_name': fm_nm,
                                'examinee_name': fm_nm,
                                'title': up_td_fm['headline'],
                                'timeline_data': up_td_fm,
                                'ai_summary': up_md_fm,
                            }
                            if cust_writable:
                                primary_r.payload = eff_payload
                                primary_r.updated_at = now()
                                db.flush()
                                rep_dict = as_record(primary_r)
                            else:
                                rep_dict = {**rep_dict, **eff_payload}
                        break
            else:
                # Also check if the user manually renamed the family member card in `cust.payload['family_members']`
                # while the report still had generic `member_name` (`母亲`)!
                for fm in (cust.payload or {}).get('family_members') or []:
                    fm_matched = (
                        (eff_payload.get('member_id') and fm.get('id') == eff_payload.get('member_id'))
                        or (cur_rep_rel != '本人' and str(fm.get('relation') or '').strip() == cur_rep_rel)
                    )
                    if fm_matched:
                        fm_nm = validate_examinee_name(str(fm.get('name') or ''))
                        if fm_nm and not is_generic_member_name(fm_nm):
                            up_td_fm, up_md_fm = normalize_or_upgrade_medical_timeline(
                                {**eff_payload, 'member_name': fm_nm, 'examinee_name': fm_nm},
                                customer_name=cust_name_for_med,
                                extra_source_files=member_sfs,
                                examinee_name=fm_nm,
                            )
                            eff_payload = {
                                **eff_payload,
                                'member_id': fm.get('id') or eff_payload.get('member_id'),
                                'member_name': fm_nm,
                                'examinee_name': fm_nm,
                                'title': up_td_fm['headline'],
                                'timeline_data': up_td_fm,
                                'ai_summary': up_md_fm,
                            }
                            if cust_writable:
                                primary_r.payload = eff_payload
                                primary_r.updated_at = now()
                                db.flush()
                                rep_dict = as_record(primary_r)
                            else:
                                rep_dict = {**rep_dict, **eff_payload}
                        break

            needs_deep, cov_cnt, tot_cnt, deep_reason = _check_report_needs_deep_reanalysis(
                db,
                eff_payload,
                member_sfs,
                has_llm=has_llm_cfg,
                has_vision=has_vision_cfg,
            )
            with deep_med_lock:
                is_running_deep = primary_r.id in deep_med_jobs
                active_job_id = ''
                for jid, jinfo in med_refresh_jobs.items():
                    if jinfo.get('report_id') == primary_r.id and jinfo.get('status') == 'running':
                        active_job_id = jid
                        is_running_deep = True
                        break
            # IMPORTANT: Do NOT auto-spawn heavy multi-image Vision OCR inside `GET /api/crm/customers/{id}`
            # on low-RAM cloud servers; let the user trigger 1-click full reanalysis explicitly via UI button.
            rep_dict['total_source_files_count'] = tot_cnt
            rep_dict['analyzed_files_count'] = tot_cnt if not needs_deep else cov_cnt
            rep_dict['needs_deep_reanalysis'] = needs_deep
            rep_dict['deep_reanalysis_reason'] = deep_reason
            rep_dict['deep_reanalyzing'] = is_running_deep
            if active_job_id:
                rep_dict['active_refresh_job_id'] = active_job_id
            if member_sfs and not rep_dict.get('source_files'):
                rep_dict['source_files'] = member_sfs
            reports.append(rep_dict)
        policy_rows = [
            r for r in visible_crm(db, user, 'crm_policy')
            if (r.payload or {}).get('customer_id') == customer_id
        ]
        policies = []
        for prow in policy_rows:
            pp_pol = dict(prow.payload or {})
            pol_fid = str(pp_pol.get('file_id') or '').strip()
            needs_pol_backfill = bool(
                pol_fid
                and (
                    not str(pp_pol.get('coverage_amount') or '').strip()
                    or not str(pp_pol.get('insurer') or '').strip()
                    or not str(pp_pol.get('policy_no') or '').strip()
                    or _parse_float_amount(pp_pol.get('annual_premium')) <= 0
                )
            )
            if needs_pol_backfill:
                try:
                    f_row = db.get(Record, pol_fid)
                    if live_record(f_row, 'crm_file'):
                        fp_pol = dict(f_row.payload or {})
                        pol_fname = str(fp_pol.get('file_name') or pp_pol.get('file_name') or '电子保单.pdf')
                        pol_txt = str(fp_pol.get('extracted_text') or '').strip()
                        if len(pol_txt) <= 16500 and PurePosixPath(pol_fname.replace('\\', '/')).suffix.lower() == '.pdf':
                            raw_b = _read_crm_file_raw_bytes(db, fp_pol)
                            if raw_b:
                                ex_fast = extract_attachment_text(
                                    app,
                                    db,
                                    filename=pol_fname,
                                    raw_bytes=raw_b,
                                    enable_vision=False,
                                    max_chars=30000,
                                )
                                fast_t = str(ex_fast.get('text') or '').strip()
                                if len(fast_t) > len(pol_txt):
                                    pol_txt = fast_t
                                    if cust_writable:
                                        cache_crm_file_extraction(
                                            db,
                                            pol_fid,
                                            text=pol_txt,
                                            method=str(ex_fast.get('method') or 'pdf_text'),
                                            inner_files=[],
                                        )
                        if pol_txt:
                            heur_list = _heuristic_extract_policies_from_text(
                                file_name=pol_fname,
                                extracted_text=pol_txt,
                                default_member_name=str(pp_pol.get('member_name') or '本人'),
                                relation_hint=str(pp_pol.get('relation') or '本人'),
                            )
                            heur0 = heur_list[0] if heur_list else {}
                            changed = False
                            if not str(pp_pol.get('coverage_amount') or '').strip():
                                cov_new = str(heur0.get('coverage_amount') or '').strip() or _extract_coverage_from_policy_text(
                                    pol_txt,
                                    category=str(pp_pol.get('category') or ''),
                                )
                                if cov_new:
                                    pp_pol['coverage_amount'] = cov_new[:40]
                                    changed = True
                            for fk in ('insurer', 'policy_no', 'payment_years', 'effective_date', 'renewal_date'):
                                if not str(pp_pol.get(fk) or '').strip() and str(heur0.get(fk) or '').strip():
                                    pp_pol[fk] = str(heur0[fk])[:80]
                                    changed = True
                            if _parse_float_amount(pp_pol.get('annual_premium')) <= 0 and _parse_float_amount(heur0.get('annual_premium')) > 0:
                                pp_pol['annual_premium'] = _parse_float_amount(heur0['annual_premium'])
                                changed = True
                            if changed:
                                if cust_writable:
                                    prow.payload = pp_pol
                                    prow.updated_at = now()
                                    db.flush()
                                policies.append({**as_record(prow), **pp_pol})
                                continue
                except Exception:
                    pass
            policies.append(as_record(prow))
        proposals = [
            as_record(r) for r in visible_crm(db, user, 'crm_proposal')
            if (r.payload or {}).get('customer_id') == customer_id
        ]
        pending_reviews = [
            as_record(r) for r in visible_crm(db, user, 'crm_review_item')
            if (r.payload or {}).get('status') == 'pending'
            and (
                (r.payload or {}).get('matched_customer_id') == customer_id
                or str((r.payload or {}).get('wechat_name') or '').strip().lower()
                == str((cust.payload or {}).get('wechat_name') or '').strip().lower()
            )
        ]
        kb_cat_id = (cust.payload or {}).get('kb_category_id')
        purge_duplicate_chat_kb_docs(db, user, customer_id=customer_id, category_id=kb_cat_id)
        kb_docs = []
        for d in shared_documents(db, user):
            dp = d.payload or {}
            if (kb_cat_id and dp.get('category_id') == kb_cat_id) or dp.get('crm_customer_id') == customer_id:
                cat_info = enrich_kb_doc_category(dp)
                kb_docs.append({
                    'id': d.id,
                    'title': dp.get('title'),
                    'path': dp.get('path'),
                    'status': dp.get('status'),
                    'category_id': dp.get('category_id'),
                    'category_path': dp.get('category_path'),
                    'crm_doc_type': dp.get('crm_doc_type') or '',
                    'media_kind': dp.get('media_kind') or '',
                    'file_category': cat_info['file_category'],
                    'file_category_label': cat_info['file_category_label'],
                    'crm_file_id': dp.get('crm_file_id'),
                    'has_binary': bool(dp.get('has_binary') or dp.get('crm_file_id')),
                    'file_name': dp.get('file_name') or '',
                    'file_ext': dp.get('file_ext') or '',
                    'file_bytes': int(dp.get('file_bytes') or 0),
                    'sender_role': dp.get('sender_role') or '',
                    'sender_label': dp.get('sender_label') or '',
                    'sent_at': dp.get('sent_at') or '',
                    'context_note': dp.get('context_note') or '',
                    'extract_method': dp.get('extract_method') or '',
                    'has_extracted_text': bool(dp.get('has_extracted_text') or dp.get('extracted_excerpt')),
                    'inner_files': dp.get('inner_files') or [],
                    'characters': len(str(dp.get('text') or '')),
                    'updated_at': d.updated_at,
                })
        kb_docs.sort(key=lambda x: (x.get('sent_at') or '', x.get('updated_at') or ''), reverse=True)
        owner_u = db.get(User, cust.owner_id) if cust.owner_id else None
        return {
            'customer': {
                **as_record(cust),
                'read_only': not can_record(db, user, cust, write=True),
                'is_own': cust.owner_id == user.id,
                'owner_name': (owner_u.name or owner_u.username) if owner_u else '',
            },
            'followups': followups,
            'filtered_chitchat_count': filtered_chitchat_count,
            'medical_reports': reports,
            'policies': policies,
            'proposals': proposals,
            'pending_reviews': pending_reviews,
            'kb_docs': kb_docs,
            'file_categories': [{'key': k, 'label': lbl} for k, lbl in EXCHANGE_FILE_CATEGORIES],
        }

    @app.get('/api/crm/customers/{customer_id}/export-kb-zip')
    def export_single_customer_kb_zip(customer_id: str, user=Depends(current), db=Depends(get_db)):
        from urllib.parse import quote
        from ..knowledge import build_knowledge_export_zip
        from ..knowledge_categories import sanitize_customer_dir_name

        cust = require_crm_row(db, user, customer_id, 'crm_customer')
        cp = cust.payload or {}
        c_name = str(cp.get('name') or cp.get('wechat_name') or '客户').strip()
        w_name = str(cp.get('wechat_name') or c_name).strip()
        cat_id = str(cp.get('kb_category_id') or '').strip()
        cat_path = str(cp.get('kb_category_path') or f'客户档案/{sanitize_customer_dir_name(w_name)}').strip()
        fname, zip_bytes = build_knowledge_export_zip(
            app,
            db,
            user,
            category_id=cat_id or 'customer_scoped',
            crm_customer_id=customer_id,
            explicit_root_prefix=cat_path,
            explicit_label=c_name,
        )
        audit(db, user, f'打包下载单个客户知识库目录（{c_name}）', customer_id)
        encoded = quote(fname)
        return Response(
            content=zip_bytes,
            media_type='application/zip',
            headers={
                'Content-Disposition': f"attachment; filename=\"customer_kb.zip\"; filename*=UTF-8''{encoded}",
            },
        )

    @app.patch('/api/crm/customers/{customer_id}')
    def patch_customer(customer_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        if ('name' in data or 'wechat_name' in data) and not bool(data.get('allow_duplicate', False)):
            cp = cust.payload or {}
            next_name = str(data.get('name', cp.get('name')) or '').strip()
            next_wname = str(data.get('wechat_name', cp.get('wechat_name')) or '').strip()
            dups = find_duplicate_name_customers(db, user, next_name, next_wname, exclude_id=customer_id)
            if dups:
                dup_row = dups[0]
                dp = dup_row.payload or {}
                dup_label = str(dp.get('name') or dp.get('wechat_name') or next_name)
                raise HTTPException(
                    status_code=409,
                    detail=f'系统中已存在完全同名客户「{dup_label}」，请确认是否仍要保存为相同名称',
                    headers={'X-Duplicate-Customer-Id': dup_row.id},
                )
        update_customer(db, user, cust, data)
        audit(db, user, '更新CRM客户档案', customer_id)
        return as_record(cust)

    @app.post('/api/crm/customers/{customer_id}/analyze-intent')
    def post_analyze_customer_intent(customer_id: str, user=Depends(current), db=Depends(get_db)):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        return reanalyze_customer_intent(app, db, user, cust, audit_fn=audit)

    @app.post('/api/crm/customers/purge-untagged')
    def post_purge_untagged_customers(data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        body = data if isinstance(data, dict) else {}
        return purge_untagged_customers(
            app,
            db,
            user,
            remove_local_export_dir=bool(body.get('remove_local_export_dir', True)),
            audit_fn=audit,
        )

    @app.delete('/api/crm/customers/{customer_id}')
    def delete_customer(
        customer_id: str,
        remove_local_dir: bool = True,
        user=Depends(current),
        db=Depends(get_db),
    ):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        res = delete_customer_cascade(app, db, user, cust, remove_local_export_dir=remove_local_dir)
        audit(db, user, '删除CRM客户档案及关联文件夹/文件/纪要', customer_id)
        return res

    # --- Family Members ---
    @app.post('/api/crm/customers/{customer_id}/family-members')
    def add_family_member(customer_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        name = str(data.get('name') or '').strip()
        if not name:
            raise HTTPException(422, '请填写家庭成员姓名/称呼')
        member = {
            'id': uid(),
            'name': name[:40],
            'relation': str(data.get('relation') or '家人').strip()[:20],
            'age': str(data.get('age') or '').strip()[:20],
            'gender': str(data.get('gender') or '').strip()[:10],
            'occupation': str(data.get('occupation') or '').strip()[:40],
            'health_notes': str(data.get('health_notes') or '').strip()[:400],
        }
        p = dict(cust.payload or {})
        members = list(p.get('family_members') or [])
        members.append(member)
        cust.payload = {**p, 'family_members': members}
        cust.updated_at = now()
        db.flush()
        audit(db, user, '新增客户家庭成员', customer_id)
        return {'member': member, 'family_members': members}

    @app.patch('/api/crm/customers/{customer_id}/family-members/{member_id}')
    def edit_family_member(customer_id: str, member_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        p = dict(cust.payload or {})
        members = list(p.get('family_members') or [])
        updated = None
        for idx, m in enumerate(members):
            if m.get('id') == member_id:
                updated = {**m, **{k: data[k] for k in ('name', 'relation', 'age', 'gender', 'occupation', 'health_notes') if k in data}}
                members[idx] = updated
                break
        if updated is None:
            raise HTTPException(404, '家庭成员不存在')
        cust.payload = {**p, 'family_members': members}
        cust.updated_at = now()
        db.flush()
        return {'member': updated, 'family_members': members}

    @app.delete('/api/crm/customers/{customer_id}/family-members/{member_id}')
    def delete_family_member(customer_id: str, member_id: str, user=Depends(current), db=Depends(get_db)):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        p = dict(cust.payload or {})
        members = [m for m in (p.get('family_members') or []) if m.get('id') != member_id]
        cust.payload = {**p, 'family_members': members}
        cust.updated_at = now()
        db.flush()
        return {'family_members': members}

    # --- Follow-ups & Meeting Minutes ---
    @app.post('/api/crm/customers/{customer_id}/followups')
    def post_followup(customer_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        row = create_followup(db, user, cust, data)
        audit(db, user, '新增客户跟进记录', row.id)
        return as_record(row)

    @app.patch('/api/crm/followups/{followup_id}')
    def patch_followup(followup_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, followup_id, 'crm_followup', write=True)
        p = dict(row.payload or {})
        cust_id = str(p.get('customer_id') or '').strip()
        if cust_id:
            cust_followups = [
                r for r in visible_crm(db, user, 'crm_followup')
                if (r.payload or {}).get('customer_id') == cust_id
            ]
            cust_followups.sort(
                key=lambda r: ((r.payload or {}).get('contact_date') or '', r.created_at or ''),
                reverse=True,
            )
            if cust_followups and cust_followups[0].id != followup_id:
                raise HTTPException(409, '仅支持编辑或追加最近一次沟通记录，历史沟通记录不可编辑')
        for k in ('summary', 'raw_content', 'next_action', 'next_follow_up_at', 'contact_date', 'source_ref'):
            if k in data:
                p[k] = data[k]
        row.payload = p
        row.updated_at = now()
        db.flush()
        return as_record(row)

    @app.delete('/api/crm/followups/{followup_id}')
    def delete_followup(followup_id: str, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, followup_id, 'crm_followup', write=True)
        mark_deleted(row, user.id)
        return {'deleted': followup_id}

    # --- Medical Reports & AI Abnormality Summarization ---
    @app.post('/api/crm/customers/{customer_id}/medical-reports')
    async def upload_medical_report(
        customer_id: str,
        member_id: str = Form(''),
        member_name: str = Form(''),
        relation: str = Form('本人'),
        report_date: str = Form(''),
        title: str = Form(''),
        report_text: str = Form(''),
        file: UploadFile | None = File(None),
        files: list[UploadFile] = File(default=[]),
        user=Depends(current),
        db=Depends(get_db),
    ):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        cp = cust.payload or {}
        resolved_member = member_name.strip() or cp.get('name') or '本人'
        resolved_relation = relation.strip() or '本人'
        for m in cp.get('family_members') or []:
            if member_id and m.get('id') == member_id:
                resolved_member = m.get('name') or resolved_member
                resolved_relation = m.get('relation') or resolved_relation
                break

        upload_items: list[UploadFile] = []
        if file and file.filename:
            upload_items.append(file)
        for uf in files or []:
            if uf and uf.filename:
                upload_items.append(uf)

        file_metas: list[dict[str, Any]] = []
        text_sections: list[str] = []
        if report_text.strip():
            text_sections.append(report_text.strip())

        has_vision_upload = bool(get_vision_llm_configs(app, db))
        for uf in upload_items[:35]:
            raw = await uf.read()
            if not raw:
                continue
            fname = uf.filename or '体检报告附件'
            ext_low = PurePosixPath(fname.replace('\\', '/')).suffix.lower()
            is_img_upload = ext_low in MEDIA_IMAGE_EXTENSIONS
            if ext_low == '.zip':
                _, _, _ = archive_and_dispatch_exchange_media(
                    app,
                    db,
                    user,
                    cust,
                    file_name=fname,
                    raw_bytes=raw,
                    doc_type='medical_report_zip',
                    sender_role='customer',
                    sender_label=f'{resolved_member}体检报告压缩包',
                    sent_at=report_date.strip() or business_today(),
                    context_note=f'受检人：{resolved_member}（{resolved_relation}）体检资料',
                    category_hint='medical',
                )
            f_meta = save_crm_binary_file(app, db, user, filename=fname, raw=raw, customer_id=customer_id, category='medical_report')
            file_metas.append(f_meta)
            cached_txt = str(f_meta.get('extracted_text') or '').strip()
            frow_cached = db.get(Record, f_meta['file_id'])
            cached_ver = str((frow_cached.payload or {}).get('ocr_engine_version') or '') if frow_cached else ''
            cached_meth = str(f_meta.get('extract_method') or '').strip()
            is_pdf_upload = ext_low == '.pdf'
            is_cached_scanned_pdf = is_pdf_upload and cached_meth in ('pdf_vision', 'pdf_ocr', 'empty', '')
            if (
                cached_meth
                and cached_txt
                and (not is_img_upload or not has_vision_upload or cached_ver == 'vision_full_v2')
                and (not is_cached_scanned_pdf or not has_vision_upload or cached_ver == 'pdf_full_v2')
            ):
                f_txt = cached_txt
            else:
                ex_res = extract_attachment_text(
                    app,
                    db,
                    filename=fname,
                    raw_bytes=raw,
                    enable_vision=True,
                    prefer_vision=True,
                    max_chars=96000,
                    max_pdf_pages=30,
                )
                f_txt = str(ex_res.get('text') or '').strip()
                ex_method = str(ex_res.get('method') or '')
                if ex_method and (f_txt or ex_res.get('inner_files')):
                    if is_pdf_upload:
                        ocr_ver = 'pdf_full_v2' if ex_method in ('pdf_vision', 'pdf_ocr', 'pdf_text') else ''
                    else:
                        ocr_ver = 'vision_full_v2' if ('vision_llm' in ex_method or not is_img_upload or not has_vision_upload) else ''
                    cache_crm_file_extraction(
                        db,
                        f_meta['file_id'],
                        text=f_txt,
                        method=ex_method,
                        inner_files=list(ex_res.get('inner_files') or []),
                        ocr_engine_version=ocr_ver,
                    )
                    f_meta['extracted_text'] = f_txt
                    f_meta['extract_method'] = ex_method
            if ext_low != '.zip':
                # Archive each uploaded photo/PDF/document individually in `客户档案/<客户名>` so batch uploads never overwrite each other
                arch_doc, _ = archive_customer_exchange_media(
                    app,
                    db,
                    user,
                    cust,
                    file_name=f_meta['file_name'],
                    raw_bytes=raw,
                    existing_file_meta=f_meta,
                    doc_type='medical_report_file',
                    sender_role='customer',
                    sender_label=f'{resolved_member}体检报告原件',
                    sent_at=report_date.strip() or business_today(),
                    context_note=f'受检成员：{resolved_member}（{resolved_relation}）',
                    doc_path_override=f"files/体检与医疗/{resolved_member}_{f_meta['file_id'][:8]}_{f_meta['file_name']}.md",
                    category_hint='medical',
                )
                f_meta['kb_doc_id'] = arch_doc.id if arch_doc else ''
            if f_txt:
                header = f'【附件：{f_meta["file_name"]}】\n' if len(upload_items) > 1 else ''
                text_sections.append(f'{header}{f_txt}')

        extracted_text = '\n\n'.join(s for s in text_sections if s).strip()
        primary_meta = file_metas[0] if file_metas else None
        if not extracted_text and file_metas:
            names_joined = '、'.join(m['file_name'] for m in file_metas[:5])
            extracted_text = f'已上传体检报告文件：{names_joined}（未识别到清晰文字，建议补充关键异常指标以便 AI 深度分析）'

        if not extracted_text:
            raise HTTPException(422, '请上传体检报告文件或粘贴体检异常内容')

        resolved_date = report_date.strip() or infer_report_date_from_text_or_filename(
            extracted_text,
            [m['file_name'] for m in file_metas],
        )

        # Find existing timeline report(s) for the same family member so one member ALWAYS maintains ONE unified timeline document
        cust_display_name = str(cp.get('name') or cp.get('wechat_name') or '客户')
        prev_reports = [
            r for r in visible_crm(db, user, 'crm_medical_report')
            if (r.payload or {}).get('customer_id') == customer_id
            and is_same_family_member_report(
                r.payload or {},
                member_id=member_id or None,
                member_name=resolved_member,
                relation=resolved_relation,
                customer_name=cust_display_name,
            )
        ]
        prev_summary = str((prev_reports[0].payload or {}).get('ai_summary') or '') if prev_reports else ''
        history_entries = [dict(r.payload or {}) for r in prev_reports[:8]]

        new_file_names = [m['file_name'] for m in file_metas]
        merged_file_ids: list[str] = []
        merged_file_names: list[str] = []
        merged_source_files: list[dict[str, Any]] = []
        hist_raw_blocks: list[str] = []
        for pr in sorted(prev_reports, key=lambda x: (str((x.payload or {}).get('report_date') or ''), x.created_at or '')):
            pp = pr.payload or {}
            p_dt = str(pp.get('report_date') or business_today())
            for fid in (pp.get('file_ids') or ([pp['file_id']] if pp.get('file_id') else [])):
                if fid and str(fid) not in merged_file_ids:
                    merged_file_ids.append(str(fid))
            p_fnames = list(pp.get('file_names') or ([pp['file_name']] if pp.get('file_name') else []))
            for fn in p_fnames:
                if fn and str(fn) not in merged_file_names:
                    merged_file_names.append(str(fn))
            for sf in (pp.get('source_files') or []):
                if isinstance(sf, dict) and sf not in merged_source_files:
                    merged_source_files.append(sf)
            p_raw = str(pp.get('raw_text') or '').strip()
            if p_raw:
                if p_raw.startswith('--- 检查记录（'):
                    hist_raw_blocks.append(p_raw)
                else:
                    p_src = '、'.join(str(x) for x in p_fnames[:2] if x) or f'{p_dt} 历史报告'
                    hist_raw_blocks.append(f'--- 检查记录（{p_dt}｜{p_src}）---\n{p_raw}')

        for m in file_metas:
            if m['file_id'] not in merged_file_ids:
                merged_file_ids.append(m['file_id'])
            if m['file_name'] not in merged_file_names:
                merged_file_names.append(m['file_name'])
            if not str(m['file_name']).lower().endswith('.zip'):
                sf_entry = {
                    'file_id': m['file_id'],
                    'file_name': m['file_name'],
                    'kb_doc_id': str(m.get('kb_doc_id') or ''),
                    'media_kind': 'image' if str(m.get('ext') or '').lower() in ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp') else 'file',
                }
                if not any(x.get('file_id') == m['file_id'] for x in merged_source_files):
                    merged_source_files.append(sf_entry)

        # CRITICAL: Also include ALL previously archived medical originals for this family member from `kb_docs`
        # (e.g., 2025 hospitalization photos synced from WeChat) so uploading a new 2022 PDF NEVER drops earlier records!
        seed_collect_payload = {
            'member_id': member_id or None,
            'member_name': resolved_member,
            'relation': resolved_relation,
            'file_ids': merged_file_ids,
            'file_names': merged_file_names,
            'source_files': merged_source_files,
        }
        all_member_sfs = _collect_member_medical_source_entries(db, user, cust, seed_collect_payload)
        newly_uploaded_fids = {str(m['file_id']) for m in file_metas if m.get('file_id')}
        prev_report_fids = set()
        for pr in prev_reports:
            pp = pr.payload or {}
            for fid in (pp.get('file_ids') or ([pp['file_id']] if pp.get('file_id') else [])):
                if fid:
                    prev_report_fids.add(str(fid))
            for sf in (pp.get('source_files') or []):
                if isinstance(sf, dict) and sf.get('file_id'):
                    prev_report_fids.add(str(sf['file_id']))

        archived_extra_blocks: list[tuple[str, str]] = []
        unanalyzed_archived_fids: set[str] = set()
        for sfe in all_member_sfs:
            sf_fid = str(sfe.get('file_id') or '').strip()
            sf_fname = str(sfe.get('file_name') or '').strip()
            if sf_fid and sf_fid not in merged_file_ids:
                merged_file_ids.append(sf_fid)
            if sf_fname and sf_fname not in merged_file_names:
                merged_file_names.append(sf_fname)
            if sf_fid and not any(x.get('file_id') == sf_fid for x in merged_source_files):
                merged_source_files.append(sfe)
            if sf_fid in newly_uploaded_fids or sf_fid in prev_report_fids:
                continue
            # Load extracted text of previously archived WeChat/KB medical original
            sf_txt = ''
            frow_arc = db.get(Record, sf_fid) if sf_fid else None
            if live_record(frow_arc, 'crm_file'):
                sf_txt = str((frow_arc.payload or {}).get('extracted_text') or '').strip()
            if not sf_txt and sfe.get('kb_doc_id'):
                krow_arc = db.get(Record, str(sfe.get('kb_doc_id') or ''))
                if live_record(krow_arc, 'knowledge'):
                    k_full = str((krow_arc.payload or {}).get('text') or '').strip()
                    for mk in ('## 图片文字识别（OCR / 视觉理解）', '## 文件内容摘录', '## 附件提取正文'):
                        if mk in k_full:
                            sf_txt = k_full.split(mk, 1)[1].strip()
                            break
            if sf_txt:
                sf_dt = infer_report_date_from_text_or_filename(sf_txt, [sf_fname]) or business_today()
                archived_extra_blocks.append((sf_dt, f'--- 检查记录（{sf_dt}｜已归档原件：{sf_fname}）---\n{sf_txt}'))
            elif sf_fid:
                unanalyzed_archived_fids.add(sf_fid)

        archived_extra_blocks.sort(key=lambda pair: pair[0])
        new_src_label = '、'.join(new_file_names[:3]) or f'{resolved_date} 录入资料'
        tagged_new_block = f'--- 检查记录（{resolved_date}｜{new_src_label}）---\n{extracted_text}'
        all_chron_blocks = [*hist_raw_blocks, *[b for _, b in archived_extra_blocks], tagged_new_block]
        full_merged_raw = '\n\n'.join(b for b in all_chron_blocks if b).strip()
        if archived_extra_blocks:
            resolved_date = max(resolved_date, *(dt for dt, _ in archived_extra_blocks))

        ai_res = summarize_medical_report(
            app,
            db,
            customer_name=cust_display_name,
            member_name=resolved_member,
            relation=resolved_relation,
            report_date=resolved_date,
            report_text=full_merged_raw,
            previous_summary=prev_summary,
            source_files=merged_file_names or new_file_names,
            source_file_entries=merged_source_files,
            history_entries=history_entries,
        )

        eff_examinee_up = str(ai_res.get('examinee_name') or '').strip()
        resolved_member, resolved_relation, synced_mid_up = sync_family_member_real_name(
            db,
            cust,
            member_id=member_id or None,
            current_member_name=str(ai_res.get('member_name') or resolved_member),
            relation=resolved_relation,
            examinee_name=eff_examinee_up,
        )
        if synced_mid_up:
            member_id = synced_mid_up
        if eff_examinee_up:
            up_td_u, up_md_u = normalize_or_upgrade_medical_timeline(
                {
                    'member_name': resolved_member,
                    'examinee_name': eff_examinee_up,
                    'relation': resolved_relation,
                    'report_date': resolved_date,
                    'file_names': merged_file_names or new_file_names,
                    'source_files': merged_source_files,
                    'timeline_data': ai_res.get('timeline_data'),
                },
                customer_name=cust_display_name,
                extra_source_files=merged_source_files,
                examinee_name=eff_examinee_up,
            )
            ai_res['timeline_data'] = up_td_u
            ai_res['ai_summary'] = up_md_u

        wechat_name = cp.get('wechat_name') or cp.get('name') or '微信客户'
        med_extra: dict[str, Any] = {
            'file_category': 'medical',
            'file_category_label': '体检与医疗',
            'sender_role': 'customer',
            'sender_label': '体检异常时间线总结',
            'sent_at': resolved_date,
        }
        kb_doc, _ = upsert_customer_kb_doc(
            db,
            user,
            wechat_name=wechat_name,
            doc_title=f'{wechat_name}-体检异常时间线-{resolved_member}',
            doc_path=f'体检报告总结_{resolved_member}.md',
            text=ai_res['ai_summary'],
            status='verified',
            crm_customer_id=customer_id,
            crm_doc_type='medical_report',
            extra_meta=med_extra,
        )

        analyzed_fids_now = [
            str(s.get('file_id') or '').strip()
            for s in merged_source_files
            if isinstance(s, dict)
            and str(s.get('file_id') or '').strip()
            and str(s.get('file_id') or '').strip() not in unanalyzed_archived_fids
        ]
        for fid_m in merged_file_ids:
            if fid_m and fid_m not in analyzed_fids_now and fid_m not in unanalyzed_archived_fids:
                analyzed_fids_now.append(fid_m)

        std_headline = str((ai_res.get('timeline_data') or {}).get('headline') or f'{resolved_member}｜异常问题时间线总结')
        manual_notes_merged: list[dict[str, str]] = []
        for pr in prev_reports:
            for mn in ((pr.payload or {}).get('manual_notes') or []):
                if isinstance(mn, dict) and str(mn.get('text') or '').strip():
                    manual_notes_merged.append(mn)
        if report_text.strip():
            manual_dt = report_date.strip() or infer_report_date_from_text_or_filename(report_text.strip(), []) or resolved_date
            manual_notes_merged.append({
                'date': manual_dt,
                'label': f'{manual_dt} 录入资料',
                'text': report_text.strip(),
            })
        if prev_reports:
            row = prev_reports[0]
            old_p = dict(row.payload or {})
            prev_ver = sum(max(1, int((r.payload or {}).get('updated_count') or 1)) for r in prev_reports)
            latest_eff_date = max(str(old_p.get('report_date') or ''), resolved_date)
            row.payload = {
                **old_p,
                'customer_id': customer_id,
                'member_id': member_id or old_p.get('member_id'),
                'member_name': resolved_member,
                'examinee_name': eff_examinee_up or old_p.get('examinee_name') or '',
                'relation': resolved_relation,
                'report_date': latest_eff_date,
                'title': title.strip() or std_headline,
                'raw_text': full_merged_raw[:180000],
                'manual_notes': manual_notes_merged,
                'file_id': primary_meta['file_id'] if primary_meta else old_p.get('file_id'),
                'file_name': primary_meta['file_name'] if primary_meta else old_p.get('file_name'),
                'file_ids': merged_file_ids,
                'file_names': merged_file_names,
                'source_files': merged_source_files,
                'uploaded_files_count': len(file_metas),
                'total_files_count': len(merged_file_ids),
                'analyzed_file_ids': analyzed_fids_now,
                'analyzed_files_count': len(analyzed_fids_now),
                'total_source_files_count': max(len(merged_source_files), len(analyzed_fids_now)),
                'analysis_version': 'pdf_full_v3',
                'timeline_data': ai_res.get('timeline_data'),
                'ai_summary': ai_res['ai_summary'],
                'abnormal_items': ai_res['abnormal_items'],
                'underwriting_notes': ai_res['underwriting_notes'],
                'follow_up_checks': ai_res['follow_up_checks'],
                'ai_mode': ai_res['ai_mode'],
                'kb_doc_id': kb_doc.id,
                'updated_count': prev_ver + 1,
            }
            row.updated_at = now()
            for dup_r in prev_reports[1:]:
                if can_record(db, user, dup_r, write=True):
                    mark_deleted(dup_r, user.id)
            db.flush()
        else:
            row = Record(
                kind='crm_medical_report',
                ip_id=None,
                owner_id=user.id,
                payload={
                    'customer_id': customer_id,
                    'member_id': member_id or None,
                    'member_name': resolved_member,
                    'examinee_name': eff_examinee_up,
                    'relation': resolved_relation,
                    'report_date': resolved_date,
                    'title': title.strip() or std_headline,
                    'raw_text': full_merged_raw[:180000],
                    'manual_notes': manual_notes_merged,
                    'file_id': primary_meta['file_id'] if primary_meta else None,
                    'file_name': primary_meta['file_name'] if primary_meta else None,
                    'file_ids': merged_file_ids,
                    'file_names': merged_file_names,
                    'source_files': merged_source_files,
                    'uploaded_files_count': len(file_metas),
                    'total_files_count': len(merged_file_ids),
                    'analyzed_file_ids': analyzed_fids_now,
                    'analyzed_files_count': len(analyzed_fids_now),
                    'total_source_files_count': max(len(merged_source_files), len(analyzed_fids_now)),
                    'analysis_version': 'pdf_full_v3',
                    'timeline_data': ai_res.get('timeline_data'),
                    'ai_summary': ai_res['ai_summary'],
                    'abnormal_items': ai_res['abnormal_items'],
                    'underwriting_notes': ai_res['underwriting_notes'],
                    'follow_up_checks': ai_res['follow_up_checks'],
                    'ai_mode': ai_res['ai_mode'],
                    'kb_doc_id': kb_doc.id,
                    'updated_count': 1,
                },
            )
            db.add(row)
            db.flush()
        _sync_member_health_notes(
            db,
            cust,
            member_id=member_id or None,
            member_name=resolved_member,
            relation=resolved_relation,
            abnormal_items=ai_res.get('abnormal_items') or [],
            report_date=resolved_date,
        )
        audit(db, user, f'上传体检报告并生成异常总结（{max(1, len(file_metas))} 份）', row.id)
        return {**as_record(row), 'uploaded_files_count': len(file_metas)}

    @app.get('/api/crm/medical-reports/{report_id}/export-pdf')
    def export_medical_report_pdf(report_id: str, request: Request, user=Depends(current), db=Depends(get_db)):
        import os
        from urllib.parse import quote
        from .medical_pdf import generate_medical_timeline_pdf_bytes, normalize_or_upgrade_medical_timeline

        row = require_crm_row(db, user, report_id, 'crm_medical_report')
        p = dict(row.payload or {})
        cust = require_crm_row(db, user, p['customer_id'], 'crm_customer')
        cp = cust.payload or {}
        cust_disp_name = str(cp.get('name') or cp.get('wechat_name') or '客户').strip()

        # Gather customer's archived medical kb_docs so `资料来源` hyperlinks resolve even on legacy rows
        kb_cat_id = cp.get('kb_category_id')
        extra_sfs: list[dict[str, Any]] = []
        for d in shared_documents(db, user):
            dp = d.payload or {}
            if (kb_cat_id and dp.get('category_id') == kb_cat_id) or dp.get('crm_customer_id') == cust.id:
                cat_info = enrich_kb_doc_category(dp)
                if cat_info['file_category'] == 'medical' and dp.get('crm_doc_type') != 'medical_report' and dp.get('crm_file_id'):
                    fn = str(dp.get('file_name') or dp.get('title') or '').strip()
                    if fn and not fn.lower().endswith('.zip'):
                        extra_sfs.append({
                            'file_id': str(dp.get('crm_file_id') or ''),
                            'file_name': fn,
                            'kb_doc_id': d.id,
                            'media_kind': str(dp.get('media_kind') or ''),
                        })

        td, _ = normalize_or_upgrade_medical_timeline(
            p,
            customer_name=cust_disp_name,
            extra_source_files=extra_sfs,
        )
        pub_url = os.environ.get('ACQUISITION_PUBLIC_URL', '').strip().rstrip('/')
        req_base = str(request.base_url).rstrip('/')
        eff_base_url = pub_url or req_base

        pdf_bytes = generate_medical_timeline_pdf_bytes(td, base_url=eff_base_url)
        headline_clean = re.sub(r'[\\/:*?"<>|]+', '_', str(td.get('headline') or '体检异常问题时间线总结')).strip()
        pdf_filename = f'{headline_clean}.pdf'
        encoded_fn = quote(pdf_filename)
        audit(db, user, f'导出体检异常时间线总结 PDF（{headline_clean}）', report_id)
        return Response(
            content=pdf_bytes,
            media_type='application/pdf',
            headers={
                'Content-Disposition': f"attachment; filename=\"medical_timeline.pdf\"; filename*=UTF-8''{encoded_fn}",
            },
        )

    @app.post('/api/crm/medical-reports/{report_id}/refresh-summary')
    def refresh_medical_report_summary(report_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, report_id, 'crm_medical_report', write=True)
        p = dict(row.payload or {})
        cust = require_crm_row(db, user, p['customer_id'], 'crm_customer', write=True)
        extra_text = str(data.get('append_text') or '').strip()
        reextract_vision = bool(data.get('reextract_vision', False))
        eff_date_override = str(data.get('report_date') or '').strip()
        async_mode = bool(data.get('async_mode', False))

        if async_mode:
            # Prune old completed jobs (> 30 min) and deduplicate concurrent refresh on the same report
            now_ts = time.time()
            with deep_med_lock:
                for old_jid in [k for k, v in med_refresh_jobs.items() if now_ts - float(v.get('updated_ts') or 0) > 1800]:
                    med_refresh_jobs.pop(old_jid, None)
                for existing_jid, existing_job in med_refresh_jobs.items():
                    if existing_job.get('report_id') == report_id and existing_job.get('status') == 'running':
                        return {
                            'async': True,
                            'job_id': existing_jid,
                            'status': existing_job['status'],
                            'percent': existing_job.get('percent', 10),
                            'stage': existing_job.get('stage', 'running'),
                            'message': existing_job.get('message', '全量解读任务正在进行中…'),
                        }
                job_id = uid()
                job_state: dict[str, Any] = {
                    'job_id': job_id,
                    'report_id': report_id,
                    'owner_id': user.id,
                    'status': 'running',
                    'percent': 5,
                    'stage': 'starting',
                    'message': '正在启动全量深度解读任务…',
                    'error': '',
                    'result': None,
                    'started_ts': now_ts,
                    'updated_ts': now_ts,
                }
                med_refresh_jobs[job_id] = job_state
                deep_med_jobs.add(report_id)

            actor_uid = user.id
            cust_id_val = cust.id

            def _progress_cb(pct: int, stage: str, msg: str) -> None:
                with deep_med_lock:
                    st = med_refresh_jobs.get(job_id)
                    if st is not None:
                        st['percent'] = pct
                        st['stage'] = stage
                        st['message'] = msg
                        st['updated_ts'] = time.time()

            def _bg_worker() -> None:
                try:
                    session_factory = getattr(app.state, 'Session', None)
                    if session_factory is None:
                        raise RuntimeError('数据库会话工厂未初始化')
                    with session_factory() as bg_db:
                        bg_user = bg_db.get(User, actor_uid)
                        bg_row = bg_db.get(Record, report_id)
                        bg_cust = bg_db.get(Record, cust_id_val)
                        if not bg_user or not live_record(bg_row, 'crm_medical_report') or not live_record(bg_cust, 'crm_customer'):
                            raise RuntimeError('体检报告或客户档案不存在')
                        _execute_full_deep_medical_reanalysis(
                            bg_db,
                            bg_user,
                            bg_row,
                            bg_cust,
                            extra_text=extra_text,
                            report_date_override=eff_date_override,
                            force_reextract=reextract_vision,
                            progress_cb=_progress_cb,
                        )
                        audit(bg_db, bg_user, '全量重读原件并刷新体检异常时间线总结', report_id)
                        bg_db.commit()
                        rep_done = as_record(bg_row)
                        has_llm_bg = bool(get_llm_config(app, bg_db))
                        still_fallback = has_llm_bg and str(rep_done.get('ai_mode') or '') != 'llm'
                        rep_done['needs_deep_reanalysis'] = still_fallback
                        rep_done['deep_reanalysis_reason'] = 'llm_fallback' if still_fallback else ''
                        rep_done['deep_reanalyzing'] = False
                    with deep_med_lock:
                        st = med_refresh_jobs.get(job_id)
                        if st is not None:
                            st['status'] = 'done'
                            st['percent'] = 100
                            st['stage'] = 'done'
                            st['message'] = (
                                '全部原件已核对，但 AI 模型本次超时降级为规则整理，建议稍后重试 AI 深度归纳'
                                if still_fallback
                                else '已完成全部原件的 AI 深度解读与异常时间线总结更新'
                            )
                            st['result'] = rep_done
                            st['updated_ts'] = time.time()
                except Exception as exc:
                    err_txt = str(exc).strip() or type(exc).__name__
                    with deep_med_lock:
                        st = med_refresh_jobs.get(job_id)
                        if st is not None:
                            st['status'] = 'error'
                            st['stage'] = 'error'
                            st['error'] = f'全量解读执行失败：{err_txt[:360]}'
                            st['message'] = st['error']
                            st['updated_ts'] = time.time()
                finally:
                    with deep_med_lock:
                        deep_med_jobs.discard(report_id)

            threading.Thread(target=_bg_worker, daemon=True, name=f'crm-med-refresh-{job_id[:8]}').start()
            return {
                'async': True,
                'job_id': job_id,
                'status': 'running',
                'percent': 5,
                'stage': 'starting',
                'message': '正在启动全量深度解读任务…',
            }

        _execute_full_deep_medical_reanalysis(
            db,
            user,
            row,
            cust,
            extra_text=extra_text,
            report_date_override=eff_date_override,
            force_reextract=reextract_vision,
        )
        audit(db, user, '全量重读原件并刷新体检异常时间线总结', report_id)
        rep_out = as_record(row)
        rep_out['needs_deep_reanalysis'] = False
        rep_out['deep_reanalyzing'] = False
        return rep_out

    @app.get('/api/crm/medical-reports/{report_id}/refresh-status/{job_id}')
    def get_medical_report_refresh_status(report_id: str, job_id: str, user=Depends(current), db=Depends(get_db)):
        require_crm_row(db, user, report_id, 'crm_medical_report')
        with deep_med_lock:
            st = med_refresh_jobs.get(job_id)
            if not st or st.get('report_id') != report_id:
                raise HTTPException(404, '未找到该全量解读任务进度（可能服务已重启，请重新点击开始）')
            return {
                'job_id': job_id,
                'report_id': report_id,
                'status': st.get('status', 'running'),
                'percent': int(st.get('percent') or 0),
                'stage': st.get('stage', ''),
                'message': st.get('message', ''),
                'error': st.get('error', ''),
                'result': st.get('result') if st.get('status') == 'done' else None,
            }

    @app.delete('/api/crm/medical-reports/{report_id}')
    def delete_medical_report(report_id: str, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, report_id, 'crm_medical_report', write=True)
        mark_deleted(row, user.id)
        return {'deleted': report_id}

    @app.post('/api/crm/customers/{customer_id}/medical-attachments/delete')
    def delete_customer_medical_attachments(
        customer_id: str,
        data: dict,
        user=Depends(current),
        db=Depends(get_db),
    ):
        from sqlalchemy import select

        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        raw_ids = data.get('doc_ids') if isinstance(data, dict) else None
        if not isinstance(raw_ids, list):
            raise HTTPException(422, '请选择要删除的检查报告附件')
        doc_ids = list(dict.fromkeys(str(x).strip() for x in raw_ids if str(x or '').strip()))
        if not doc_ids:
            raise HTTPException(422, '请选择要删除的检查报告附件')
        if len(doc_ids) > 200:
            raise HTTPException(422, '单次最多批量删除 200 份附件')

        cp = cust.payload or {}
        kb_cat_id = cp.get('kb_category_id')
        wanted = set(doc_ids)

        matched_rows: list[Record] = []
        for drow in list(shared_documents(db, user)):
            if drow.id not in wanted:
                continue
            dp = drow.payload or {}
            belongs_customer = (kb_cat_id and dp.get('category_id') == kb_cat_id) or dp.get('crm_customer_id') == customer_id
            if not belongs_customer:
                continue
            cat_info = enrich_kb_doc_category(dp)
            if cat_info['file_category'] != 'medical' or dp.get('crm_doc_type') == 'medical_report':
                continue
            if not can_record(db, user, drow, write=True):
                raise HTTPException(403, '无权删除该检查报告附件')
            matched_rows.append(drow)

        if not matched_rows:
            raise HTTPException(404, '未找到可删除的检查报告附件')

        deleted_doc_ids: list[str] = []
        deleted_names: list[str] = []
        candidate_file_ids: set[str] = set()
        for drow in matched_rows:
            dp = drow.payload or {}
            deleted_doc_ids.append(drow.id)
            fname = str(dp.get('file_name') or dp.get('title') or drow.id).strip()
            deleted_names.append(fname)
            fid = str(dp.get('crm_file_id') or '').strip()
            if fid:
                candidate_file_ids.add(fid)
            mark_deleted(drow, user.id)
        db.flush()

        deleted_doc_id_set = set(deleted_doc_ids)
        # Only remove `crm_file` records & binaries when no other live document/policy/proposal/followup references them.
        still_referenced_fids: set[str] = set()
        if candidate_file_ids:
            for krow in db.scalars(select(Record).where(Record.kind == 'knowledge')):
                if live_record(krow, 'knowledge'):
                    rfid = str((krow.payload or {}).get('crm_file_id') or '').strip()
                    if rfid in candidate_file_ids:
                        still_referenced_fids.add(rfid)
            for other_kind in ('crm_policy', 'crm_proposal', 'crm_followup'):
                for orow in db.scalars(select(Record).where(Record.kind == other_kind)):
                    if live_record(orow, other_kind):
                        op = orow.payload or {}
                        rfid = str(op.get('file_id') or '').strip()
                        if rfid in candidate_file_ids:
                            still_referenced_fids.add(rfid)
                        for extra_fid in (op.get('file_ids') or []):
                            ef = str(extra_fid or '').strip()
                            if ef in candidate_file_ids:
                                still_referenced_fids.add(ef)

        removed_file_ids = candidate_file_ids - still_referenced_fids
        deleted_disk_names: set[str] = set()
        thumbs_dir = Path(app.state.data_dir) / 'crm-thumbs'
        for fid in removed_file_ids:
            frow = db.get(Record, fid)
            if live_record(frow, 'crm_file'):
                dname = str((frow.payload or {}).get('disk_name') or '').strip()
                if dname:
                    deleted_disk_names.add(dname)
                mark_deleted(frow, user.id)
                for thumb_suffix in ('_thumb_v1.jpg', '_prev_v1.jpg'):
                    try:
                        (thumbs_dir / f'{fid}{thumb_suffix}').unlink(missing_ok=True)
                    except OSError:
                        pass
        db.flush()

        if deleted_disk_names:
            still_used_disk = {
                str((r.payload or {}).get('disk_name') or '')
                for r in db.scalars(select(Record).where(Record.kind == 'crm_file'))
                if live_record(r, 'crm_file')
            }
            files_dir = Path(app.state.data_dir) / 'crm-files'
            storage = getattr(app.state, 'storage', None)
            for dname in deleted_disk_names - still_used_disk:
                if dname and '/' not in dname and '\\' not in dname:
                    p_disk = files_dir / dname
                    if p_disk.is_file():
                        try:
                            p_disk.unlink()
                        except OSError:
                            pass
                    if storage is not None:
                        client = storage.read_client(db)
                        if client is not None:
                            try:
                                client.delete_object(client.build_key(f'crm-files/{dname}'))
                            except Exception:
                                pass

        # Prune deleted attachment references from this customer's live medical timeline reports.
        deleted_name_set = set(deleted_names)
        for rep_row in visible_crm(db, user, 'crm_medical_report'):
            rp = dict(rep_row.payload or {})
            if rp.get('customer_id') != customer_id:
                continue
            changed = False
            old_sfs = list(rp.get('source_files') or [])
            new_sfs = [
                sf for sf in old_sfs
                if not (
                    isinstance(sf, dict)
                    and (
                        str(sf.get('kb_doc_id') or '').strip() in deleted_doc_id_set
                        or str(sf.get('file_id') or '').strip() in candidate_file_ids
                    )
                )
            ]
            if len(new_sfs) != len(old_sfs):
                rp['source_files'] = new_sfs
                changed = True

            old_fids = [str(x or '').strip() for x in (rp.get('file_ids') or [])]
            old_fnames = list(rp.get('file_names') or [])
            if old_fids:
                kept_fids: list[str] = []
                kept_fnames: list[str] = []
                aligned = len(old_fnames) == len(old_fids)
                for idx, fid in enumerate(old_fids):
                    if fid in candidate_file_ids:
                        changed = True
                        continue
                    kept_fids.append(fid)
                    if aligned:
                        kept_fnames.append(old_fnames[idx])
                if changed:
                    rp['file_ids'] = kept_fids
                    if aligned:
                        rp['file_names'] = kept_fnames
                    elif old_fnames:
                        rp['file_names'] = [fn for fn in old_fnames if str(fn or '').strip() not in deleted_name_set]

            cur_primary_fid = str(rp.get('file_id') or '').strip()
            if cur_primary_fid and cur_primary_fid in candidate_file_ids:
                rp['file_id'] = (rp.get('file_ids') or [''])[0]
                changed = True

            old_afids = [str(x or '').strip() for x in (rp.get('analyzed_file_ids') or [])]
            new_afids = [fid for fid in old_afids if fid not in candidate_file_ids]
            if len(new_afids) != len(old_afids):
                rp['analyzed_file_ids'] = new_afids
                rp['analyzed_files_count'] = len(new_afids)
                changed = True

            if changed:
                remaining_sfs = _collect_member_medical_source_entries(db, user, cust, rp)
                rp['total_source_files_count'] = len(remaining_sfs)
                rep_row.payload = rp
                rep_row.updated_at = now()

        db.flush()
        audit(db, user, f'删除客户检查报告附件（{len(deleted_doc_ids)} 份）', customer_id)
        return {
            'ok': True,
            'deleted_count': len(deleted_doc_ids),
            'deleted_doc_ids': deleted_doc_ids,
            'deleted_file_ids': sorted(removed_file_ids),
            'deleted_names': deleted_names,
        }

    # --- Family Policies & Renewal Tracking ---
    def _extract_policy_entries_from_upload(
        db,
        *,
        file_name: str,
        raw_bytes: bytes | None,
        file_id: str | None,
        extracted_text: str,
        default_member_name: str,
        relation_hint: str,
        force_extract: bool = False,
    ) -> tuple[list[dict[str, Any]], str]:
        text = str(extracted_text or '').strip()
        if (force_extract or not text) and raw_bytes:
            try:
                ex_res = extract_attachment_text(
                    app,
                    db,
                    filename=file_name,
                    raw_bytes=raw_bytes,
                    enable_vision=True,
                    max_chars=30000,
                )
                text = str(ex_res.get('text') or '').strip()
                ex_method = str(ex_res.get('method') or '').strip()
                if file_id and ex_method and text:
                    cache_crm_file_extraction(
                        db,
                        file_id,
                        text=text,
                        method=ex_method,
                        inner_files=list(ex_res.get('inner_files') or []),
                    )
            except Exception:
                pass
        if not text:
            try:
                parsed_items = extract_policies_from_document(
                    app,
                    db,
                    file_name=file_name,
                    extracted_text='',
                    default_member_name=default_member_name,
                    relation_hint=relation_hint,
                )
                return list(parsed_items or []), ''
            except Exception:
                return [], ''
        try:
            parsed_items = list(
                extract_policies_from_document(
                    app,
                    db,
                    file_name=file_name,
                    extracted_text=text,
                    default_member_name=default_member_name,
                    relation_hint=relation_hint,
                )
                or []
            )
        except Exception:
            parsed_items = []

        # Multi-page full-text + Hybrid PDF Vision OCR safety net when coverage_amount or core fields are missing
        parsed_items, text = supplement_policy_pdf_with_vision(
            app,
            db,
            file_name=file_name,
            raw_bytes=raw_bytes,
            file_id=file_id,
            current_text=text,
            parsed_items=parsed_items,
            default_member_name=default_member_name,
            relation_hint=relation_hint,
            cache_fn=cache_crm_file_extraction,
        )
        return parsed_items, text

    def _has_recognized_policy_fields(parsed: dict[str, Any] | None) -> bool:
        if not isinstance(parsed, dict):
            return False
        return bool(
            str(parsed.get('insurer') or '').strip()
            or str(parsed.get('policy_no') or '').strip()
            or str(parsed.get('coverage_amount') or '').strip()
            or _parse_float_amount(parsed.get('annual_premium')) > 0
            or str(parsed.get('renewal_date') or '').strip()
            or str(parsed.get('effective_date') or '').strip()
        )

    def _merge_policy_payload(
        db,
        cust: Record,
        *,
        customer_id: str,
        user_member_id: str,
        resolved_member: str,
        user_relation: str,
        user_category: str,
        user_product_name: str,
        user_insurer: str,
        user_policy_no: str,
        user_coverage: str,
        user_premium: float,
        user_payment_years: str,
        user_effective_date: str,
        user_renewal_date: str,
        user_status: str,
        user_notes: str,
        parsed: dict[str, Any] | None,
        file_meta: dict[str, Any] | None,
        fallback_excerpt: str,
        apply_user_single_fields: bool,
    ) -> tuple[dict[str, Any], bool]:
        p_item = parsed if isinstance(parsed, dict) else {}
        recognized = _has_recognized_policy_fields(p_item)
        user_prod = user_product_name.strip()
        parsed_prod = str(p_item.get('product_name') or '').strip()
        final_prod = (
            user_prod
            or parsed_prod
            or (PurePosixPath(file_meta['file_name']).stem if file_meta else '')
        )[:120]

        parsed_cat = str(p_item.get('category') or '').strip()
        if not user_prod and parsed_cat in POLICY_CATEGORIES and parsed_cat != '其他':
            final_cat = parsed_cat
        else:
            final_cat = user_category.strip() or (parsed_cat if parsed_cat in POLICY_CATEGORIES else '医疗险')

        parsed_member = str(p_item.get('member_name') or '').strip()
        parsed_rel = str(p_item.get('relation') or '').strip()
        if not user_prod and parsed_member and parsed_member not in ('本人', '未知', '客户'):
            final_member = parsed_member[:40]
            final_relation = (parsed_rel or user_relation.strip() or '本人')[:20]
        else:
            final_member = resolved_member[:40]
            final_relation = (user_relation.strip() or parsed_rel or '本人')[:20]

        resolved_member_id = user_member_id or None
        if not resolved_member_id and final_member:
            try:
                resolved_member_id = _ensure_family_member_on_customer(
                    db,
                    cust,
                    member_name=final_member,
                    relation=final_relation,
                )
            except Exception:
                resolved_member_id = None

        final_insurer = (user_insurer.strip() or str(p_item.get('insurer') or '').strip())[:80]
        final_pol_no = (
            (user_policy_no.strip() if apply_user_single_fields else '')
            or str(p_item.get('policy_no') or '').strip()
        )[:80]
        final_cov = (user_coverage.strip() or str(p_item.get('coverage_amount') or '').strip())[:40]
        parsed_prem = _parse_float_amount(p_item.get('annual_premium'))
        final_prem = (user_premium if (apply_user_single_fields and user_premium > 0) else parsed_prem)
        final_pay_years = (user_payment_years.strip() or str(p_item.get('payment_years') or '').strip())[:30]
        final_eff = (user_effective_date.strip() or str(p_item.get('effective_date') or '').strip())[:20] or None
        final_ren = (user_renewal_date.strip() or str(p_item.get('renewal_date') or '').strip())[:20] or None
        final_status = (user_status.strip() or str(p_item.get('status') or '').strip() or '生效中')[:20]
        final_notes = (
            user_notes.strip()
            or str(p_item.get('notes') or '').strip()
            or str(fallback_excerpt or '')[:300]
        )[:1000]

        payload = {
            'customer_id': customer_id,
            'member_id': resolved_member_id,
            'member_name': final_member,
            'relation': final_relation,
            'category': final_cat,
            'product_name': final_prod,
            'insurer': final_insurer,
            'policy_no': final_pol_no,
            'coverage_amount': final_cov,
            'annual_premium': final_prem,
            'payment_years': final_pay_years,
            'effective_date': final_eff,
            'renewal_date': final_ren,
            'status': final_status,
            'notes': final_notes,
            'file_id': file_meta['file_id'] if file_meta else None,
            'file_name': file_meta['file_name'] if file_meta else None,
            'auto_recognized': recognized,
        }
        return payload, recognized

    @app.post('/api/crm/customers/{customer_id}/policies')
    async def create_policy(
        customer_id: str,
        member_id: str = Form(''),
        member_name: str = Form(''),
        relation: str = Form('本人'),
        category: str = Form('医疗险'),
        product_name: str = Form(''),
        insurer: str = Form(''),
        policy_no: str = Form(''),
        coverage_amount: str = Form(''),
        annual_premium: str = Form('0'),
        payment_years: str = Form(''),
        effective_date: str = Form(''),
        renewal_date: str = Form(''),
        status: str = Form('生效中'),
        notes: str = Form(''),
        file: UploadFile | None = File(None),
        files: list[UploadFile] = File(default=[]),
        user=Depends(current),
        db=Depends(get_db),
    ):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        upload_items: list[UploadFile] = []
        if file and file.filename:
            upload_items.append(file)
        for uf in files or []:
            if uf and uf.filename:
                upload_items.append(uf)

        if not product_name.strip() and not upload_items:
            raise HTTPException(422, '请填写保单产品名称或上传电子保单文件')

        try:
            prem = float(annual_premium or 0)
        except ValueError:
            prem = 0.0

        resolved_member = member_name.strip() or (cust.payload or {}).get('name') or '本人'
        created_rows: list[Record] = []
        recognized_count = 0
        zip_policies_created = 0

        if upload_items:
            for idx_f, uf in enumerate(upload_items[:30]):
                raw = await uf.read()
                if not raw:
                    continue
                fname = uf.filename or f'电子保单_{idx_f + 1}.pdf'
                ext_low = PurePosixPath(fname.replace('\\', '/')).suffix.lower()
                if ext_low == '.zip':
                    _, _, disp = archive_and_dispatch_exchange_media(
                        app,
                        db,
                        user,
                        cust,
                        file_name=fname,
                        raw_bytes=raw,
                        doc_type='wechat_file',
                        sender_role='customer',
                        sender_label='家庭保单压缩包',
                        sent_at=effective_date.strip() or business_today(),
                        category_hint='policy',
                    )
                    z_cnt = int((disp or {}).get('policies_created') or 0)
                    zip_policies_created += z_cnt
                    recognized_count += z_cnt
                    continue

                f_meta = save_crm_binary_file(app, db, user, filename=fname, raw=raw, customer_id=customer_id, category='policy')
                _, arch_dest = archive_customer_exchange_media(
                    app,
                    db,
                    user,
                    cust,
                    file_name=f_meta['file_name'],
                    raw_bytes=raw,
                    existing_file_meta=f_meta,
                    doc_type='policy_file',
                    sender_role='customer',
                    sender_label='家庭保单附件',
                    sent_at=effective_date.strip() or business_today(),
                    context_note=(
                        f"保单：{product_name.strip()}（被保人：{resolved_member}）"
                        if product_name.strip()
                        else f'保单附件（被保人：{resolved_member}）'
                    ),
                    category_hint='policy',
                )
                parsed_list, extracted_txt = _extract_policy_entries_from_upload(
                    db,
                    file_name=f_meta['file_name'],
                    raw_bytes=raw,
                    file_id=f_meta['file_id'],
                    extracted_text=str(arch_dest.get('extracted_excerpt') or ''),
                    default_member_name=resolved_member,
                    relation_hint=relation.strip() or '本人',
                )
                if product_name.strip() or len(parsed_list) <= 1:
                    entries = [parsed_list[0]] if parsed_list else [{}]
                else:
                    entries = parsed_list[:20]

                for p_idx, p_item in enumerate(entries):
                    pol_payload, is_rec = _merge_policy_payload(
                        db,
                        cust,
                        customer_id=customer_id,
                        user_member_id=member_id,
                        resolved_member=resolved_member,
                        user_relation=relation,
                        user_category=category,
                        user_product_name=product_name if (idx_f == 0 and p_idx == 0) else '',
                        user_insurer=insurer if (idx_f == 0 and p_idx == 0) else '',
                        user_policy_no=policy_no if (idx_f == 0 and p_idx == 0) else '',
                        user_coverage=coverage_amount if (idx_f == 0 and p_idx == 0) else '',
                        user_premium=prem if (idx_f == 0 and p_idx == 0) else 0.0,
                        user_payment_years=payment_years if (idx_f == 0 and p_idx == 0) else '',
                        user_effective_date=effective_date if (idx_f == 0 and p_idx == 0) else '',
                        user_renewal_date=renewal_date if (idx_f == 0 and p_idx == 0) else '',
                        user_status=status,
                        user_notes=notes if (idx_f == 0 and p_idx == 0) else '',
                        parsed=p_item,
                        file_meta=f_meta,
                        fallback_excerpt=extracted_txt,
                        apply_user_single_fields=(idx_f == 0 and p_idx == 0),
                    )
                    if is_rec:
                        recognized_count += 1
                    prow = Record(
                        kind='crm_policy',
                        ip_id=None,
                        owner_id=user.id,
                        payload=pol_payload,
                    )
                    db.add(prow)
                    created_rows.append(prow)

            db.flush()
            total_created = len(created_rows) + zip_policies_created
            if created_rows:
                audit(db, user, f'上传并识别客户家庭保单（{total_created} 份）', customer_id)
                return {
                    **as_record(created_rows[0]),
                    'uploaded_count': total_created,
                    'recognized_count': recognized_count,
                    'items': [as_record(r) for r in created_rows],
                }
            if zip_policies_created > 0:
                audit(db, user, f'批量解压并识别客户家庭保单（{zip_policies_created} 份）', customer_id)
            return {
                'ok': True,
                'uploaded_count': total_created,
                'recognized_count': recognized_count,
                'items': [],
            }

        row = Record(
            kind='crm_policy',
            ip_id=None,
            owner_id=user.id,
            payload={
                'customer_id': customer_id,
                'member_id': member_id or None,
                'member_name': resolved_member,
                'relation': relation.strip() or '本人',
                'category': category.strip() or '医疗险',
                'product_name': product_name.strip()[:120],
                'insurer': insurer.strip()[:80],
                'policy_no': policy_no.strip()[:80],
                'coverage_amount': coverage_amount.strip()[:40],
                'annual_premium': prem,
                'payment_years': payment_years.strip()[:30],
                'effective_date': effective_date.strip()[:20] or None,
                'renewal_date': renewal_date.strip()[:20] or None,
                'status': status.strip() or '生效中',
                'notes': notes.strip()[:1000],
                'file_id': None,
                'file_name': None,
            },
        )
        db.add(row)
        db.flush()
        audit(db, user, '新增客户家庭保单', row.id)
        return {**as_record(row), 'uploaded_count': 1, 'recognized_count': 0, 'items': [as_record(row)]}

    @app.post('/api/crm/policies/{policy_id}/recognize')
    def recognize_policy(policy_id: str, data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, policy_id, 'crm_policy', write=True)
        p = dict(row.payload or {})
        file_id = str(p.get('file_id') or '').strip()
        if not file_id:
            raise HTTPException(422, '该保单尚未关联电子保单附件，无法自动识别')
        f_row = db.get(Record, file_id)
        if not live_record(f_row, 'crm_file'):
            raise HTTPException(404, '关联的保单附件不存在')
        fp = dict(f_row.payload or {})
        fname = str(fp.get('file_name') or p.get('file_name') or '电子保单.pdf')
        raw_bytes = _read_crm_file_raw_bytes(db, fp)
        force = bool((data or {}).get('force'))
        parsed_list, extracted_txt = _extract_policy_entries_from_upload(
            db,
            file_name=fname,
            raw_bytes=raw_bytes,
            file_id=file_id,
            extracted_text='' if force else str(fp.get('extracted_text') or ''),
            default_member_name=str(p.get('member_name') or '本人'),
            relation_hint=str(p.get('relation') or '本人'),
            force_extract=force,
        )
        if not parsed_list:
            raise HTTPException(422, '未能从保单附件中识别出有效文字，请确认附件清晰完整或重新上传原件')

        parsed = parsed_list[0]
        updated_fields: list[str] = []
        fname_stem = PurePosixPath(fname).stem.strip()
        cur_prod = str(p.get('product_name') or '').strip()
        new_prod = str(parsed.get('product_name') or '').strip()
        if new_prod and (not cur_prod or cur_prod == fname_stem or '电子保单' in cur_prod):
            if new_prod != cur_prod:
                p['product_name'] = new_prod[:120]
                updated_fields.append('product_name')

        new_cat = str(parsed.get('category') or '').strip()
        if new_cat in POLICY_CATEGORIES and new_cat != '其他' and (not p.get('category') or cur_prod == fname_stem or '电子保单' in cur_prod):
            if p.get('category') != new_cat:
                p['category'] = new_cat
                updated_fields.append('category')

        for field in ('insurer', 'policy_no', 'coverage_amount', 'payment_years', 'effective_date', 'renewal_date'):
            new_val = str(parsed.get(field) or '').strip()
            if new_val and (force or not str(p.get(field) or '').strip()):
                p[field] = new_val
                updated_fields.append(field)

        new_prem = _parse_float_amount(parsed.get('annual_premium'))
        if new_prem > 0 and (force or _parse_float_amount(p.get('annual_premium')) <= 0):
            p['annual_premium'] = new_prem
            updated_fields.append('annual_premium')

        new_mem = str(parsed.get('member_name') or '').strip()
        cur_mem = str(p.get('member_name') or '').strip()
        if new_mem and new_mem not in ('本人', '未知', '客户'):
            if not cur_mem or cur_mem == '本人' or (force and cur_mem != new_mem and validate_examinee_name(new_mem)):
                p['member_name'] = new_mem[:40]
                updated_fields.append('member_name')

        if parsed.get('notes') and not str(p.get('notes') or '').strip():
            p['notes'] = str(parsed['notes'])[:1000]
            updated_fields.append('notes')
        elif extracted_txt and not str(p.get('notes') or '').strip():
            p['notes'] = extracted_txt[:300]

        p['auto_recognized'] = _has_recognized_policy_fields(parsed) or bool(updated_fields)
        row.payload = p
        row.updated_at = now()
        db.flush()
        audit(db, user, '自动识别客户家庭保单', row.id)
        return {
            **as_record(row),
            'recognized': bool(updated_fields or _has_recognized_policy_fields(parsed)),
            'updated_fields': updated_fields,
        }

    @app.patch('/api/crm/policies/{policy_id}')
    def patch_policy(policy_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, policy_id, 'crm_policy', write=True)
        p = dict(row.payload or {})
        for k in ('member_name', 'relation', 'category', 'product_name', 'insurer', 'policy_no',
                  'coverage_amount', 'annual_premium', 'payment_years', 'effective_date', 'renewal_date', 'status', 'notes'):
            if k in data:
                p[k] = data[k]
        row.payload = p
        row.updated_at = now()
        db.flush()
        return as_record(row)

    @app.delete('/api/crm/policies/{policy_id}')
    def delete_policy(policy_id: str, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, policy_id, 'crm_policy', write=True)
        mark_deleted(row, user.id)
        return {'deleted': policy_id}

    # --- Product Recommendation & Proposal Storage ---
    @app.post('/api/crm/customers/{customer_id}/proposals/recommend')
    def recommend_proposal(customer_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        cp = cust.payload or {}
        followups = [r.payload or {} for r in visible_crm(db, user, 'crm_followup') if (r.payload or {}).get('customer_id') == customer_id]
        reports = [r.payload or {} for r in visible_crm(db, user, 'crm_medical_report') if (r.payload or {}).get('customer_id') == customer_id]
        policies = [r.payload or {} for r in visible_crm(db, user, 'crm_policy') if (r.payload or {}).get('customer_id') == customer_id]
        demand_notes = str(data.get('demand_notes') or '').strip()

        rec = generate_product_recommendation(
            app,
            db,
            user,
            customer=cp,
            family_members=cp.get('family_members') or [],
            medical_reports=reports,
            policies=policies,
            followups=followups,
            demand_notes=demand_notes,
        )
        title = str(data.get('title') or '').strip() or f"{cp.get('name') or cp.get('wechat_name')}家庭保障配置方案（{business_today()}）"
        wechat_name = cp.get('wechat_name') or cp.get('name') or '微信客户'
        kb_doc, _ = upsert_customer_kb_doc(
            db,
            user,
            wechat_name=wechat_name,
            doc_title=title,
            doc_path=f'files/方案与计划书/产品推荐方案_{business_today()}_{uid()[:6]}.md',
            text=rec['content_md'],
            status='verified',
            crm_customer_id=customer_id,
            crm_doc_type='proposal',
            extra_meta={
                'media_kind': 'file',
                'file_category': 'proposal',
                'file_category_label': '方案与计划书',
                'sender_role': 'self',
                'sender_label': 'AI推荐方案',
                'sent_at': business_today(),
            },
        )
        row = Record(
            kind='crm_proposal',
            ip_id=None,
            owner_id=user.id,
            payload={
                'customer_id': customer_id,
                'title': title,
                'proposal_type': 'ai_recommended',
                'demand_notes': demand_notes,
                'recommended_products': rec['recommended_products'],
                'content_md': rec['content_md'],
                'product_kb_ids': rec['product_kb_ids'],
                'matched_kb_titles': rec['matched_kb_titles'],
                'ai_mode': rec['ai_mode'],
                'kb_doc_id': kb_doc.id,
                'file_id': None,
                'file_name': None,
            },
        )
        db.add(row)
        cust.payload = {**cp, 'has_proposal': True, 'deal_status': '已出方案' if cp.get('deal_status') in ('潜在沟通', '需求调研') else cp.get('deal_status')}
        cust.updated_at = now()
        db.flush()
        audit(db, user, '生成客户智能产品推荐方案', row.id)
        return as_record(row)

    @app.post('/api/crm/customers/{customer_id}/proposals/upload')
    async def upload_proposal(
        customer_id: str,
        title: str = Form(''),
        demand_notes: str = Form(''),
        file: UploadFile | None = File(None),
        files: list[UploadFile] = File(default=[]),
        user=Depends(current),
        db=Depends(get_db),
    ):
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        cp = cust.payload or {}
        upload_items: list[UploadFile] = []
        if file and file.filename:
            upload_items.append(file)
        for uf in files or []:
            if uf and uf.filename:
                upload_items.append(uf)
        if not upload_items:
            raise HTTPException(422, '请选择要上传的方案文件')

        created_rows: list[Record] = []
        for idx_f, uf in enumerate(upload_items[:30]):
            raw = await uf.read()
            if not raw:
                continue
            file_meta = save_crm_binary_file(app, db, user, filename=uf.filename or 'proposal.xlsx', raw=raw, customer_id=customer_id, category='proposal')
            prop_kb_doc, _ = archive_customer_exchange_media(
                app,
                db,
                user,
                cust,
                file_name=file_meta['file_name'],
                raw_bytes=raw,
                existing_file_meta=file_meta,
                doc_type='proposal_file',
                sender_role='self',
                sender_label='我发送方案',
                sent_at=business_today(),
                context_note=title.strip() or demand_notes.strip() or '发送给客户的沟通配置方案',
                category_hint='proposal',
            )
            item_title = (
                (f'{title.strip()}（{file_meta["file_name"]}）' if (title.strip() and len(upload_items) > 1) else title.strip())
                or file_meta['file_name']
            )
            row = Record(
                kind='crm_proposal',
                ip_id=None,
                owner_id=user.id,
                payload={
                    'customer_id': customer_id,
                    'title': item_title,
                    'proposal_type': 'uploaded_file',
                    'demand_notes': demand_notes.strip(),
                    'recommended_products': [],
                    'content_md': '',
                    'product_kb_ids': [],
                    'matched_kb_titles': [],
                    'file_id': file_meta['file_id'],
                    'file_name': file_meta['file_name'],
                    'file_bytes': file_meta['bytes'],
                    'kb_doc_id': prop_kb_doc.id,
                },
            )
            db.add(row)
            created_rows.append(row)
        if not created_rows:
            raise HTTPException(422, '上传的方案文件为空')
        cust.payload = {**cp, 'has_proposal': True, 'proposal_need': '已出方案'}
        cust.updated_at = now()
        db.flush()
        audit(db, user, f'上传客户沟通方案文件（{len(created_rows)} 份）', created_rows[0].id)
        return {**as_record(created_rows[0]), 'uploaded_count': len(created_rows), 'items': [as_record(r) for r in created_rows]}

    @app.delete('/api/crm/proposals/{proposal_id}')
    def delete_proposal(proposal_id: str, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, proposal_id, 'crm_proposal', write=True)
        mark_deleted(row, user.id)
        return {'deleted': proposal_id}

    @app.post('/api/crm/customers/{customer_id}/kb-files')
    async def upload_customer_exchange_files(
        customer_id: str,
        files: list[UploadFile] = File(...),
        sender_role: str = Form('customer'),
        file_category: str = Form('auto'),
        note: str = Form(''),
        user=Depends(current),
        db=Depends(get_db),
    ):
        """Directly upload files or images exchanged between user and customer into `客户档案/<客户名>` with auto/explicit classification."""
        cust = require_crm_row(db, user, customer_id, 'crm_customer', write=True)
        if not files:
            raise HTTPException(422, '请选择要归档的往来文件或图片')
        s_role = 'self' if sender_role == 'self' else 'customer'
        s_label = '我发送' if s_role == 'self' else '客户发送'
        cat_choice = str(file_category or 'auto').strip()
        created_docs = []
        dispatch_totals = {'unpacked_files': 0, 'policies_created': 0, 'medical_reports_created': 0, 'proposals_created': 0}
        for f in files[:30]:
            raw = await f.read()
            if not raw:
                continue
            fname = f.filename or 'attachment.bin'
            ext = PurePosixPath(fname).suffix.lower()
            is_pure_image = ext in ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp') and cat_choice in ('auto', '', 'image')
            dtype = 'wechat_image' if is_pure_image else 'wechat_file'
            kb_doc, _, disp_stats = archive_and_dispatch_exchange_media(
                app,
                db,
                user,
                cust,
                file_name=fname,
                raw_bytes=raw,
                doc_type=dtype,
                sender_role=s_role,
                sender_label=s_label,
                sent_at=business_today(),
                context_note=note.strip(),
                category_hint='' if cat_choice == 'auto' else cat_choice,
            )
            for k in dispatch_totals:
                dispatch_totals[k] += int(disp_stats.get(k) or 0)
            created_docs.append(as_record(kb_doc))
        audit(db, user, f'上传并分类归档客户往来文件/图片至知识库（{len(created_docs)} 份）', customer_id)
        return {'ok': True, 'uploaded': len(created_docs), 'items': created_docs, **dispatch_totals}

    @app.get('/api/crm/files/{file_id}')
    def download_crm_file(
        file_id: str,
        inline: bool = False,
        thumb: bool = False,
        preview: bool = False,
        user=Depends(current),
        db=Depends(get_db),
    ):
        import mimetypes

        row = require_crm_row(db, user, file_id, 'crm_file')
        p = row.payload or {}
        dname = str(p.get('disk_name') or '').strip()
        if not dname or '/' in dname or '\\' in dname:
            raise HTTPException(404, '附件文件已不存在')
        path = Path(app.state.data_dir) / 'crm-files' / dname
        fname = str(p.get('file_name') or path.name)
        ext_low = str(p.get('ext') or PurePosixPath(fname).suffix).lower()

        # Server-side top-cropped thumbnail (`thumb=1`) & GPU-texture-safe preview (`preview=1`)
        # so ultra-tall WeChat stitched screenshots (>16,384 px) never render blank white in Chrome/WebKit!
        if (thumb or preview) and ext_low in MEDIA_IMAGE_EXTENSIONS:
            try:
                from PIL import Image as _PILImage

                cache_dir = Path(app.state.data_dir) / 'crm-thumbs'
                cache_name = f'{file_id}_thumb_v1.jpg' if thumb else f'{file_id}_prev_v1.jpg'
                cache_p = cache_dir / cache_name
                if cache_p.is_file():
                    return FileResponse(
                        cache_p,
                        media_type='image/jpeg',
                        headers={'Cache-Control': 'private, max-age=86400'},
                    )
                with IMAGE_DECODE_SEMAPHORE:
                    if cache_p.is_file():
                        return FileResponse(
                            cache_p,
                            media_type='image/jpeg',
                            headers={'Cache-Control': 'private, max-age=86400'},
                        )
                    raw_img_bytes = _read_crm_file_raw_bytes(db, p)
                    if raw_img_bytes:
                        img = None
                        work_img = None
                        try:
                            img = _open_normalized_rgb_image(raw_img_bytes)
                            del raw_img_bytes
                            if img is not None:
                                w, h = img.size
                                if thumb:
                                    crop_h = min(h, max(w, int(w * 1.15))) if h > int(w * 1.35) else h
                                    work_img = img.crop((0, 0, w, crop_h)) if crop_h < h else img
                                    max_edge = 560
                                    if max(work_img.size) > max_edge:
                                        scale = max_edge / float(max(work_img.size))
                                        resized = work_img.resize(
                                            (max(1, int(work_img.size[0] * scale)), max(1, int(work_img.size[1] * scale))),
                                            _PILImage.Resampling.LANCZOS,
                                        )
                                        if work_img is not img:
                                            work_img.close()
                                        work_img = resized
                                    buf = io.BytesIO()
                                    work_img.save(buf, format='JPEG', quality=85, optimize=True)
                                    jpg_bytes = buf.getvalue()
                                    try:
                                        cache_dir.mkdir(parents=True, exist_ok=True)
                                        cache_p.write_bytes(jpg_bytes)
                                    except OSError:
                                        pass
                                    return Response(
                                        content=jpg_bytes,
                                        media_type='image/jpeg',
                                        headers={'Cache-Control': 'private, max-age=86400'},
                                    )
                                if preview and max(w, h) > 15500:
                                    scale = 15500.0 / float(max(w, h))
                                    work_img = img.resize(
                                        (max(1, int(w * scale)), max(1, int(h * scale))),
                                        _PILImage.Resampling.LANCZOS,
                                    )
                                    buf = io.BytesIO()
                                    work_img.save(buf, format='JPEG', quality=88, optimize=True)
                                    jpg_bytes = buf.getvalue()
                                    try:
                                        cache_dir.mkdir(parents=True, exist_ok=True)
                                        cache_p.write_bytes(jpg_bytes)
                                    except OSError:
                                        pass
                                    return Response(
                                        content=jpg_bytes,
                                        media_type='image/jpeg',
                                        headers={'Cache-Control': 'private, max-age=86400'},
                                    )
                        finally:
                            if work_img is not None and work_img is not img:
                                try:
                                    work_img.close()
                                except Exception:
                                    pass
                            if img is not None:
                                try:
                                    img.close()
                                except Exception:
                                    pass
                            gc.collect()
            except Exception:
                pass

        guessed_mime, _ = mimetypes.guess_type(fname)
        if ext_low == '.pdf':
            guessed_mime = 'application/pdf'
        storage = getattr(app.state, 'storage', None)
        # For inline PDF previews inside our modal iframe, always serve directly from our same-origin endpoint with
        # `Content-Disposition: inline` so Aliyun OSS default-domain forced-download rules never break in-page viewing.
        if inline and ext_low == '.pdf':
            from urllib.parse import quote as _url_quote

            encoded_pdf_name = _url_quote(fname or 'document.pdf', safe='')
            pdf_headers = {
                'Content-Disposition': f"inline; filename=\"document.pdf\"; filename*=UTF-8''{encoded_pdf_name}",
                'Cache-Control': 'private, max-age=300',
            }
            if path.is_file():
                return FileResponse(path, media_type='application/pdf', headers=pdf_headers)
            if storage is not None:
                try:
                    raw_pdf = storage.read_record_bytes(p, path, db=db)
                except FileNotFoundError:
                    raise HTTPException(404, '附件文件已不存在')
                return Response(content=raw_pdf, media_type='application/pdf', headers=pdf_headers)
            raise HTTPException(404, '附件文件已不存在')
        if storage is not None:
            return storage.serve_record_file(
                p,
                path,
                media_type=guessed_mime or 'application/octet-stream',
                filename=fname,
                inline=inline,
                db=db,
                not_found_detail='附件文件已不存在',
            )
        if not path.exists():
            raise HTTPException(404, '附件文件已不存在')
        if inline:
            return FileResponse(path, media_type=guessed_mime or 'application/octet-stream')
        return FileResponse(path, filename=fname, media_type=guessed_mime or 'application/octet-stream')

    # --- AI Review Approval Queue (检阅审批) ---
    @app.get('/api/crm/review-queue')
    def list_review_queue(status: str = 'pending', user=Depends(current), db=Depends(get_db)):
        rows = visible_crm(db, user, 'crm_review_item')
        if status and status != 'all':
            rows = [r for r in rows if (r.payload or {}).get('status') == status]
        return [as_record(r) for r in rows]

    @app.post('/api/crm/review-queue/{item_id}/approve')
    def post_approve_review(item_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, item_id, 'crm_review_item', write=True)
        res = approve_review_item(db, user, row, data)
        audit(db, user, '审批采纳微信AI沟通归纳', item_id)
        return res

    @app.post('/api/crm/review-queue/{item_id}/reject')
    def post_reject_review(item_id: str, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, item_id, 'crm_review_item', write=True)
        row.payload = {**(row.payload or {}), 'status': 'rejected', 'rejected_at': now()}
        row.updated_at = now()
        db.flush()
        return as_record(row)

    @app.post('/api/crm/review-queue/batch-approve')
    def post_batch_approve(data: dict, user=Depends(current), db=Depends(get_db)):
        ids = data.get('ids') if isinstance(data.get('ids'), list) else []
        if not ids:
            rows = [r for r in visible_crm(db, user, 'crm_review_item') if (r.payload or {}).get('status') == 'pending' and can_record(db, user, r, write=True)]
        else:
            rows = [require_crm_row(db, user, str(k), 'crm_review_item', write=True) for k in ids[:50]]
        approved = []
        for r in rows:
            if (r.payload or {}).get('status') == 'pending':
                approved.append(approve_review_item(db, user, r))
        audit(db, user, f'批量审批采纳微信AI归纳（{len(approved)} 条）', 'batch')
        return {'approved_count': len(approved)}

    # --- WorkBuddy / WeChat Sync Center ---
    def _build_export_config_payload(cfg_payload: dict | None) -> dict:
        from datetime import date as _date, timedelta as _td

        p = cfg_payload if isinstance(cfg_payload, dict) else {}
        today_s = business_today()
        time_mode = str(p.get('export_time_mode') or 'recent_days').strip()
        if time_mode not in ('recent_days', 'since_date'):
            time_mode = 'recent_days'
        try:
            lookback_days = max(1, min(365, int(p.get('export_lookback_days') or 1)))
        except (TypeError, ValueError):
            lookback_days = 1
        raw_since = str(p.get('export_since_date') or '').strip()
        export_since_date = ''
        if raw_since and re.fullmatch(r'\d{4}-\d{2}-\d{2}', raw_since):
            export_since_date = today_s if raw_since > today_s else raw_since
        if time_mode == 'since_date' and export_since_date:
            computed_since = export_since_date
        else:
            computed_since = (_date.fromisoformat(today_s) - _td(days=lookback_days)).isoformat()
        tags = [str(t).strip() for t in (p.get('whitelist_tags') or []) if str(t).strip()]
        return {
            'ok': True,
            'archive_dir': str(p.get('local_export_dir') or '').strip(),
            'local_kb_sync_dir': str(p.get('local_kb_sync_dir') or '').strip(),
            'tags': tags,
            'time_mode': time_mode,
            'lookback_days': lookback_days,
            'since_date': computed_since,
            'export_since_date': export_since_date,
            'include_groups': False,
            # Manual Step-3 import was removed: Step-2 automatic CRM push is now always enabled by default.
            'auto_push_after_export': True,
            'crm_skill_version': getattr(workbuddy_bridge, 'WORKBUDDY_SKILL_VERSION', '2.1.2'),
            'decrypt_skill_version': getattr(workbuddy_bridge, 'WECHAT_DECRYPT_SKILL_VERSION', '1.2.7'),
            'skill_trigger_prompt': workbuddy_bridge.build_skill_trigger_prompt(),
        }

    @app.get('/api/crm/wechat-sync/config')
    def get_wechat_sync_config(user=Depends(current), db=Depends(get_db)):
        return public_sync_config(get_sync_config_row(db, user))

    @app.get('/api/crm/bot/export-config')
    def get_bot_export_config(request: Request, db=Depends(get_db)):
        """Live export configuration readable by `crm-wechat-sync` v2.0 Skill & MCP via `X-CRM-Sync-Token`."""
        user, _ = _auth_cookie_or_sync_token(request, db)
        row = get_sync_config_row(db, user)
        return {**_build_export_config_payload(row.payload or {}), 'updated_at': row.updated_at}

    @app.post('/api/crm/bot/export-status')
    def post_bot_export_status(request: Request, data: dict, db=Depends(get_db)):
        """Report automatic WorkBuddy export/sync status (succeeded/failed) so the CRM page surfaces errors immediately."""
        user, _ = _auth_cookie_or_sync_token(request, db)
        row = get_sync_config_row(db, user)
        status_val = str((data or {}).get('status') or 'failed').strip().lower()
        if status_val not in ('succeeded', 'failed', 'running'):
            status_val = 'failed'
        err_msg = str((data or {}).get('error') or '').strip()[:500]
        summary_msg = str((data or {}).get('summary') or '').strip()[:500]
        row.payload = {
            **(row.payload or {}),
            'last_auto_sync_status': status_val,
            'last_auto_sync_error': err_msg if status_val == 'failed' else '',
            'last_auto_sync_summary': summary_msg,
            'last_auto_sync_at': now(),
        }
        row.updated_at = now()
        db.flush()
        return {'ok': True, 'status': status_val, 'last_auto_sync_at': row.payload['last_auto_sync_at']}

    @app.put('/api/crm/wechat-sync/config')
    def put_wechat_sync_config(data: dict, user=Depends(current), db=Depends(get_db)):
        row = get_sync_config_row(db, user)
        p = dict(row.payload or {})
        if 'local_export_dir' in data:
            p['local_export_dir'] = str(data['local_export_dir'] or '').strip()[:300]
        if 'export_time_mode' in data and data['export_time_mode'] in ('recent_days', 'since_date'):
            p['export_time_mode'] = data['export_time_mode']
        if 'export_lookback_days' in data:
            try:
                p['export_lookback_days'] = max(1, min(365, int(data['export_lookback_days'])))
            except (TypeError, ValueError):
                pass
        if 'export_since_date' in data:
            p['export_since_date'] = _validate_since_date(str(data['export_since_date'] or ''))
        if 'auto_push_after_export' in data:
            p['auto_push_after_export'] = bool(data['auto_push_after_export'])
        if 'filter_mode' in data and data['filter_mode'] in ('ai_business', 'label_whitelist', 'all'):
            p['filter_mode'] = data['filter_mode']
        if 'whitelist_tags' in data:
            existing_custom = (
                normalize_custom_wechat_tags(p.get('custom_tags'))
                if isinstance(p.get('custom_tags'), list)
                else list(public_sync_config(row).get('custom_tags') or [])
            )
            raw = data['whitelist_tags']
            if isinstance(raw, str):
                p['whitelist_tags'] = [t.strip() for t in raw.replace('，', ',').split(',') if t.strip()][:40]
            elif isinstance(raw, list):
                p['whitelist_tags'] = [str(t).strip() for t in raw if str(t).strip()][:40]
            if 'custom_tags' not in data:
                extra_custom = normalize_custom_wechat_tags(
                    [t for t in p.get('whitelist_tags') or [] if t not in ('保险', '咨询', '客户')]
                )
                p['custom_tags'] = normalize_custom_wechat_tags([*existing_custom, *extra_custom])
        if 'custom_tags' in data:
            p['custom_tags'] = normalize_custom_wechat_tags(data['custom_tags'])
        if 'source_tag_rules' in data and isinstance(data['source_tag_rules'], list):
            p['source_tag_rules'] = [
                {'keyword': str(x.get('keyword') or '').strip(), 'source': str(x.get('source') or '').strip()}
                for x in data['source_tag_rules']
                if isinstance(x, dict) and str(x.get('keyword') or '').strip() and str(x.get('source') or '').strip()
            ] or DEFAULT_SOURCE_TAG_RULES
        if 'auto_approve' in data:
            p['auto_approve'] = bool(data['auto_approve'])
        if 'auto_scan_enabled' in data:
            p['auto_scan_enabled'] = bool(data['auto_scan_enabled'])
        if 'auto_import_enabled' in data:
            p['auto_import_enabled'] = bool(data['auto_import_enabled'])
        if 'auto_import_time' in data:
            raw_t = str(data['auto_import_time'] or '').strip()
            if not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', raw_t):
                raise HTTPException(422, '自动导入时间格式需为 HH:MM（例如 09:30）')
            p['auto_import_time'] = raw_t
        if 'auto_scan_interval_minutes' in data:
            try:
                p['auto_scan_interval_minutes'] = max(15, min(1440, int(data['auto_scan_interval_minutes'])))
            except (TypeError, ValueError):
                pass
        if 'include_groups' in data:
            p['include_groups'] = bool(data['include_groups'])
        if 'summary_skill_prompt' in data:
            p['summary_skill_prompt'] = str(data['summary_skill_prompt'] or '').strip()[:4000] or DEFAULT_SUMMARY_SKILL_PROMPT
        row.payload = p
        row.updated_at = now()
        db.flush()
        audit(db, user, '更新CRM微信与WorkBuddy同步配置', row.id)
        return public_sync_config(row)

    @app.post('/api/crm/wechat-sync/auto-import/run-now')
    def post_auto_import_run_now(user=Depends(current), db=Depends(get_db)):
        """Manually trigger the scheduled auto-import once (server reads the folder when it can)."""
        cfg = dict(get_sync_config_row(db, user).payload or {})
        dir_path = str(cfg.get('local_export_dir') or '').strip()
        if not dir_path:
            raise HTTPException(422, '请先设置微信聊天记录保存目录')
        if not server_can_read_dir(dir_path):
            return {
                'ok': True,
                'started': False,
                'reason': 'agent_required',
                'message': f'当前服务器无法直接读取 {dir_path}，将由本机执行端在设定时间读取并推送；也可点击「实时获取聊天记录」立即导入。',
            }
        claim_auto_import(db, user, trigger='manual_run_now')
        user_id = str(user.id)
        db.commit()
        run_auto_import_in_background(app, user_id, convs=None, trigger='manual_run_now')
        return {'ok': True, 'started': True, 'message': '已开始执行自动导入（仅打标签客户，增量），完成后刷新查看结果'}

    @app.post('/api/crm/wechat-sync/token')
    def post_rotate_sync_token(user=Depends(current), db=Depends(get_db)):
        res = rotate_sync_token(db, user, app=app)
        audit(db, user, '重置CRM微信同步密钥', user.id)
        return res

    @app.post('/api/crm/wechat-sync/skill-bundle')
    def post_workbuddy_skill_bundle(request: Request, data: dict, user=Depends(current), db=Depends(get_db)):
        """Return pre-authorized skill files + sync token so the local companion agent can install in 1 click."""
        cfg_row = get_sync_config_row(db, user)
        tok = ensure_sync_token(app, db, user)
        archive_dir = str(data.get('archive_dir') or (cfg_row.payload or {}).get('local_export_dir') or '').strip()
        if archive_dir:
            cfg_row.payload = {**(cfg_row.payload or {}), 'local_export_dir': archive_dir}
            cfg_row.updated_at = now()
            db.flush()
        base_url = str(request.base_url).rstrip('/')
        export_defaults = _build_export_config_payload(cfg_row.payload or {})
        files = build_skill_files_dict(
            server_url=base_url,
            sync_token=tok['sync_token'],
            token_prefix=tok['sync_token_prefix'],
            archive_dir=archive_dir,
            export_defaults=export_defaults,
        )
        decrypt_files = workbuddy_bridge.load_bundled_decrypt_skill_files()
        return {
            'server_url': base_url,
            'sync_token': tok['sync_token'],
            'sync_token_prefix': tok['sync_token_prefix'],
            'archive_dir': archive_dir,
            'bootstrap_url': f"{base_url}/api/crm/wechat-sync/bootstrap.py?token={tok['sync_token']}",
            'remote_mcp_url': f"{base_url}/api/crm/mcp?token={tok['sync_token']}",
            'crm_skill_version': getattr(workbuddy_bridge, 'WORKBUDDY_SKILL_VERSION', '2.1.2'),
            'decrypt_skill_version': getattr(workbuddy_bridge, 'WECHAT_DECRYPT_SKILL_VERSION', '1.2.7'),
            'skill_trigger_prompt': workbuddy_bridge.build_skill_trigger_prompt(),
            'files': files,
            'decrypt_files': decrypt_files,
        }

    @app.get('/api/crm/wechat-sync/crm-skill-bundle')
    def get_crm_and_decrypt_skill_bundle(request: Request, db=Depends(get_db)):
        """Transmit BOTH `crm-wechat-sync` (v2.1.2) and `wechat-4x-decrypt` (v1.2.7) skill files via token/cookie."""
        user, _ = _auth_cookie_or_sync_token(request, db)
        cfg_row = get_sync_config_row(db, user)
        export_defaults = _build_export_config_payload(cfg_row.payload or {})
        base_url = str(request.base_url).rstrip('/')
        crm_files = build_skill_files_dict(
            server_url=base_url,
            archive_dir=export_defaults['archive_dir'],
            export_defaults=export_defaults,
        )
        decrypt_files = workbuddy_bridge.load_bundled_decrypt_skill_files()
        return {
            'ok': True,
            'crm_skill_version': getattr(workbuddy_bridge, 'WORKBUDDY_SKILL_VERSION', '2.1.2'),
            'decrypt_skill_version': getattr(workbuddy_bridge, 'WECHAT_DECRYPT_SKILL_VERSION', '1.2.7'),
            'crm_files': crm_files,
            'decrypt_files': decrypt_files,
            'files': decrypt_files,
        }

    @app.get('/api/crm/wechat-sync/decrypt-skill-bundle')
    def get_decrypt_skill_bundle(request: Request, db=Depends(get_db)):
        """Transmit the bundled `wechat-4x-decrypt` skill files to local/remote MCP or WorkBuddy."""
        _auth_cookie_or_sync_token(request, db)
        decrypt_files = workbuddy_bridge.load_bundled_decrypt_skill_files()
        return {
            'ok': True,
            'skill_name': 'wechat-4x-decrypt',
            'version': getattr(workbuddy_bridge, 'WECHAT_DECRYPT_SKILL_VERSION', '1.2.7'),
            'target_dir': '~/.workbuddy/skills/wechat-4x-decrypt',
            'pip_packages': ['zstandard', 'pycryptodome', 'pysilk'],
            'file_count': len(decrypt_files),
            'files': decrypt_files,
        }

    @app.get('/api/crm/wechat-sync/bootstrap.py')
    def get_workbuddy_bootstrap_script(request: Request, archive_dir: str = '', db=Depends(get_db)):
        """Self-bootstrapping Python installer fetched by WorkBuddy when `crm-wechat-sync` v2.0 / `wechat-4x-decrypt` is not yet installed."""
        user, _ = _auth_cookie_or_sync_token(request, db)
        cfg_row = get_sync_config_row(db, user)
        tok = ensure_sync_token(app, db, user)
        resolved_dir = str(archive_dir or (cfg_row.payload or {}).get('local_export_dir') or '').strip()
        base_url = str(request.base_url).rstrip('/')
        code = build_workbuddy_bootstrap_python_script(
            server_url=base_url,
            sync_token=tok['sync_token'],
            archive_dir=resolved_dir,
            export_defaults=_build_export_config_payload(cfg_row.payload or {}),
        )
        return Response(content=code.encode('utf-8'), media_type='text/x-python; charset=utf-8')

    @app.get('/api/crm/wechat-sync/oneclick-installer')
    def download_oneclick_installer(
        request: Request,
        os_type: str = 'macos',
        archive_dir: str = '',
        user=Depends(current),
        db=Depends(get_db),
    ):
        """Download a double-clickable one-click WorkBuddy skill installer (.command or .bat) with token pre-filled."""
        cfg_row = get_sync_config_row(db, user)
        tok = ensure_sync_token(app, db, user)
        resolved_dir = str(archive_dir or (cfg_row.payload or {}).get('local_export_dir') or '').strip()
        base_url = str(request.base_url).rstrip('/')
        filename, raw_bytes = build_oneclick_installer_script(
            os_type,
            server_url=base_url,
            sync_token=tok['sync_token'],
            archive_dir=resolved_dir,
            export_defaults=_build_export_config_payload(cfg_row.payload or {}),
        )
        audit(db, user, f'下载WorkBuddy一键安装器（{os_type}）', user.id)
        return Response(
            content=raw_bytes,
            media_type='application/octet-stream',
            headers={'Content-Disposition': f'attachment; filename="{filename}"'},
        )

    def _require_loopback_host(request: Request):
        client_host = (request.client.host if request.client else '') or ''
        req_host = (request.url.hostname or '').lower()
        if client_host not in ('127.0.0.1', '::1', 'localhost', 'testclient') or req_host not in ('127.0.0.1', 'localhost', '::1', 'testserver'):
            raise HTTPException(
                403,
                '当前正在访问远程线上服务，请先安装或升级「获客空间本机执行端（v3.4+）」以在您自己的电脑上弹窗选择目录并指挥 WorkBuddy。',
            )

    @app.post('/api/crm/wechat-sync/local-host/status')
    def local_host_workbuddy_status(request: Request, user=Depends(current)):
        _require_loopback_host(request)
        return {**workbuddy_bridge.get_workbuddy_local_status(), 'bridge_mode': 'local_host'}

    @app.post('/api/crm/wechat-sync/local-host/pick-directory')
    def local_host_pick_directory(request: Request, data: dict, user=Depends(current), db=Depends(get_db)):
        _require_loopback_host(request)
        res = workbuddy_bridge.open_native_directory_picker(
            prompt=str(data.get('prompt') or '请选择或新建微信聊天记录保存目录'),
            initial_dir=str(data.get('initial_dir') or ''),
        )
        if not res.get('cancelled') and res.get('path'):
            save_to_config = bool(data.get('save_to_config', True))
            config_key = str(data.get('config_key') or 'local_export_dir').strip()
            if save_to_config and config_key in ('local_export_dir', 'local_kb_sync_dir'):
                cfg_row = get_sync_config_row(db, user)
                cfg_row.payload = {**(cfg_row.payload or {}), config_key: res['path']}
                cfg_row.updated_at = now()
                db.flush()
        return {**res, 'bridge_mode': 'local_host'}

    @app.post('/api/crm/wechat-sync/local-host/open-dir')
    def local_host_open_dir(request: Request, data: dict, user=Depends(current)):
        _require_loopback_host(request)
        raw_path = str(data.get('path') or '').strip()
        if not raw_path:
            raise HTTPException(422, '请先指定保存目录')
        ok = workbuddy_bridge.open_directory_in_explorer(raw_path)
        return {'ok': ok, 'path': raw_path}

    @app.post('/api/crm/wechat-sync/local-host/install-skills')
    def local_host_install_skills(request: Request, data: dict, user=Depends(current), db=Depends(get_db)):
        _require_loopback_host(request)
        cfg_row = get_sync_config_row(db, user)
        tok = ensure_sync_token(app, db, user)
        archive_dir = str(data.get('archive_dir') or (cfg_row.payload or {}).get('local_export_dir') or '').strip()
        base_url = str(request.base_url).rstrip('/')
        res = workbuddy_bridge.install_workbuddy_crm_skill(
            server_url=base_url,
            sync_token=tok['sync_token'],
            archive_dir=archive_dir,
            export_defaults=_build_export_config_payload(cfg_row.payload or {}),
            init_wx4_venv=bool(data.get('init_wx4_venv', False)),
        )
        saved_dir = str((res.get('status') or {}).get('saved_archive_dir') or archive_dir)
        if saved_dir:
            cfg_row.payload = {**(cfg_row.payload or {}), 'local_export_dir': saved_dir}
            cfg_row.updated_at = now()
            db.flush()
        audit(db, user, '本机一键安装配置WorkBuddy技能', user.id)
        return {**res, 'bridge_mode': 'local_host'}

    @app.post('/api/crm/wechat-sync/local-host/reload-skill-rules')
    def local_host_reload_skill_rules(request: Request, data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        """Write updated rules into local WorkBuddy skill config.json and run the skill to re-read latest CRM rules."""
        _require_loopback_host(request)
        body = data if isinstance(data, dict) else {}
        cfg_row = get_sync_config_row(db, user)
        tok = ensure_sync_token(app, db, user)
        export_defaults = _build_export_config_payload(cfg_row.payload or {})
        archive_dir = str(body.get('archive_dir') or export_defaults.get('archive_dir') or '').strip()
        if archive_dir:
            export_defaults['archive_dir'] = archive_dir
        base_url = str(request.base_url).rstrip('/')
        # Commit latest DB state before invoking the skill subprocess which reads `/api/crm/bot/export-config`
        db.commit()
        res = workbuddy_bridge.reload_workbuddy_skill_rules(
            server_url=base_url,
            sync_token=tok['sync_token'],
            archive_dir=archive_dir,
            export_defaults=export_defaults,
        )
        return {**res, 'bridge_mode': 'local_host'}

    def _validate_since_date(raw: str) -> str:
        s = str(raw or '').strip()
        if not s:
            return ''
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', s):
            raise HTTPException(422, '起始日期格式无效，请使用 YYYY-MM-DD')
        today = business_today()
        if s > today:
            raise HTTPException(422, f'起始日期不能晚于当天 0 点（最晚可选 {today}）')
        return s

    @app.post('/api/crm/wechat-sync/local-host/run-export')
    def local_host_run_export(request: Request, data: dict, user=Depends(current), db=Depends(get_db)):
        _require_loopback_host(request)
        cfg_row = get_sync_config_row(db, user)
        tok = ensure_sync_token(app, db, user)
        save_dir = str(data.get('save_dir') or (cfg_row.payload or {}).get('local_export_dir') or '').strip()
        if save_dir:
            cfg_row.payload = {**(cfg_row.payload or {}), 'local_export_dir': save_dir}
            cfg_row.updated_at = now()
            db.flush()
        base_url = str(request.base_url).rstrip('/')
        # Commit config/token before subprocess calls back into /api/crm/wechat-sync/push
        db.commit()
        return workbuddy_bridge.run_workbuddy_export_command(
            target_mode=str(data.get('target_mode') or 'all').strip(),
            tags=data.get('tags') if isinstance(data.get('tags'), list) else [],
            contact_name=str(data.get('contact_name') or '').strip(),
            since_date=_validate_since_date(str(data.get('since_date') or '')),
            include_groups=bool(data.get('include_groups', False)),
            save_dir=save_dir,
            server_url=base_url,
            sync_token=tok['sync_token'],
            force=bool(data.get('force', True)),
        )

    @app.post('/api/crm/wechat-sync/local-host/register-mcp')
    def local_host_register_mcp(request: Request, data: dict, user=Depends(current), db=Depends(get_db)):
        _require_loopback_host(request)
        cfg_row = get_sync_config_row(db, user)
        tok = ensure_sync_token(app, db, user)
        archive_dir = str(data.get('archive_dir') or (cfg_row.payload or {}).get('local_export_dir') or '').strip()
        base_url = str(request.base_url).rstrip('/')
        res = workbuddy_bridge.register_workbuddy_mcp_server(
            server_url=base_url,
            sync_token=tok['sync_token'],
            archive_dir=archive_dir,
        )
        audit(db, user, '本机自动注册WorkBuddy官方MCP配置', user.id)
        return {**res, 'bridge_mode': 'local_host'}

    @app.post('/api/crm/wechat-sync/local-host/launch-workbuddy')
    def local_host_launch_workbuddy(request: Request, data: dict, user=Depends(current)):
        _require_loopback_host(request)
        prompt = str(data.get('prompt') or '').strip()
        return {**workbuddy_bridge.launch_workbuddy_with_prompt(prompt), 'bridge_mode': 'local_host'}

    @app.post('/api/crm/wechat-sync/local-host/scheduler-status')
    def local_host_scheduler_status(request: Request, user=Depends(current)):
        _require_loopback_host(request)
        return {**workbuddy_bridge.get_local_scheduler_status(), 'bridge_mode': 'local_host'}

    # --- Scheme 1 & 3: WorkBuddy Command Queue + Scheduled Sync Rules ---
    @app.get('/api/crm/workbuddy/commands')
    def get_workbuddy_commands(limit: int = 40, user=Depends(current), db=Depends(get_db)):
        return list_wb_commands(db, user, limit=max(1, min(100, limit)))

    @app.post('/api/crm/workbuddy/commands')
    def post_workbuddy_command(data: dict, user=Depends(current), db=Depends(get_db)):
        return create_wb_command(db, user, data, audit_fn=audit)

    @app.post('/api/crm/workbuddy/commands/{cmd_id}/cancel')
    def post_cancel_workbuddy_command(cmd_id: str, user=Depends(current), db=Depends(get_db)):
        return cancel_wb_command(db, user, cmd_id)

    @app.get('/api/crm/workbuddy/schedules')
    def get_workbuddy_schedules(user=Depends(current), db=Depends(get_db)):
        return {'items': list_wb_schedules(db, user)}

    @app.post('/api/crm/workbuddy/schedules')
    def post_workbuddy_schedule(data: dict, user=Depends(current), db=Depends(get_db)):
        return upsert_wb_schedule(db, user, data, audit_fn=audit)

    @app.put('/api/crm/workbuddy/schedules/{sched_id}')
    def put_workbuddy_schedule(sched_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        return upsert_wb_schedule(db, user, data, sched_id=sched_id, audit_fn=audit)

    @app.delete('/api/crm/workbuddy/schedules/{sched_id}')
    def del_workbuddy_schedule(sched_id: str, user=Depends(current), db=Depends(get_db)):
        return delete_wb_schedule(db, user, sched_id)

    @app.post('/api/crm/workbuddy/schedules/{sched_id}/trigger')
    def post_trigger_workbuddy_schedule(sched_id: str, user=Depends(current), db=Depends(get_db)):
        return trigger_wb_schedule_now(db, user, sched_id, audit_fn=audit)

    @app.get('/api/crm/wechat-sync/skill-package')
    def download_workbuddy_skill_package(request: Request, user=Depends(current), db=Depends(get_db)):
        cfg_row = get_sync_config_row(db, user)
        cfg = public_sync_config(cfg_row)
        tok = ensure_sync_token(app, db, user)
        base_url = str(request.base_url).rstrip('/')
        zip_bytes = build_workbuddy_skill_zip(
            server_url=base_url,
            token_prefix=str(cfg.get('sync_token_prefix') or tok['sync_token_prefix']),
            sync_token=tok['sync_token'],
            archive_dir=str(cfg.get('local_export_dir') or ''),
            export_defaults=_build_export_config_payload(cfg_row.payload or {}),
        )
        return Response(
            content=zip_bytes,
            media_type='application/zip',
            headers={'Content-Disposition': 'attachment; filename="crm-wechat-sync-workbuddy-skill.zip"'},
        )

    @app.post('/api/crm/wechat-sync/push')
    def push_wechat_conversations(request: Request, data: dict, db=Depends(get_db)):
        """Endpoint callable directly by local WorkBuddy Skill (`X-CRM-Sync-Token`) or logged-in browser."""
        user, _ = _auth_cookie_or_sync_token(request, db)
        raw_convs = data.get('conversations')
        if not isinstance(raw_convs, list) or not raw_convs:
            raise HTTPException(422, '请传入至少一条 conversations 微信会话记录')
        if len(raw_convs) > 100:
            raise HTTPException(422, '单次推送最多 100 位联系人，请分批提交')
        channel = str(data.get('channel') or 'workbuddy_skill')[:40]
        force = bool(data.get('force', False))
        skip_filter = bool(data.get('skip_filter', False))
        return ingest_wechat_conversations(
            app, db, user, raw_convs, channel=channel, force=force, skip_filter=skip_filter, audit_fn=audit
        )

    @app.post('/api/crm/wechat-sync/scan-local')
    def scan_local_wechat_dir(data: dict, user=Depends(current), db=Depends(get_db)):
        cfg_row = get_sync_config_row(db, user)
        dir_path = str(data.get('dir_path') or (cfg_row.payload or {}).get('local_export_dir') or '').strip()
        include_groups = bool(data.get('include_groups', (cfg_row.payload or {}).get('include_groups', False)))
        force = bool(data.get('force', False))
        convs, ignored = scan_local_wechat_export_dir(dir_path, include_groups=include_groups)
        if not convs:
            return {
                'scanned': 0,
                'business_matched': 0,
                'kb_docs_written': 0,
                'review_items_created': 0,
                'ignored': ignored[:30],
                'message': '目录中未扫描到可导入的微信聊天记录（支持 .md/.txt/.csv/.json）',
            }
        res = ingest_wechat_conversations(app, db, user, convs, channel='local_dir_scan', force=force, audit_fn=audit)
        res['ignored'] = ignored[:30]
        return res

    @app.post('/api/crm/wechat-sync/sync-daily')
    def sync_wechat_folder_daily(request: Request, data: dict, db=Depends(get_db)):
        """One-click real-time folder sync: parse customer folders, analyze thoughts/intent, and import BY DAY into Customer Follow-ups.
        Callable by logged-in browser OR local WorkBuddy `crm-wechat-sync` v2.0 Skill (`X-CRM-Sync-Token` with virtual `files`).
        """
        user, auth_mode = _auth_cookie_or_sync_token(request, db)
        cfg_row = get_sync_config_row(db, user)
        dir_path = str(data.get('dir_path') or (cfg_row.payload or {}).get('local_export_dir') or '').strip()
        if dir_path:
            cfg_row.payload = {**(cfg_row.payload or {}), 'local_export_dir': dir_path}
            cfg_row.updated_at = now()
            db.flush()

        include_groups = bool(data.get('include_groups', False))
        since_date = _validate_since_date(str(data.get('since_date') or ''))
        contact_filter = str(data.get('contact_filter') or '').strip()
        raw_req_tags = data.get('required_tags')
        required_tags = [str(t).strip() for t in raw_req_tags if str(t).strip()] if isinstance(raw_req_tags, list) else []
        strict_tag_only = bool(data.get('strict_tag_only', False))
        force = bool(data.get('force', False))

        virtual_files = data.get('files')
        if isinstance(virtual_files, list) and virtual_files:
            convs, ignored = parse_virtual_export_files(virtual_files, include_groups=include_groups)
        else:
            if not dir_path:
                raise HTTPException(422, '请先选择本地微信聊天记录保存目录')
            if auth_mode == 'token' and not server_can_read_dir(dir_path):
                raise HTTPException(422, '远程 Token 推送请通过 files 字段提交已导出的聊天文件')
            root = Path(dir_path).expanduser()
            if not root.exists() or not root.is_dir():
                return {
                    'ok': True,
                    'scanned': 0,
                    'customers_synced': 0,
                    'customers_created': 0,
                    'days_created': 0,
                    'days_updated': 0,
                    'days_unchanged': 0,
                    'kb_docs_written': 0,
                    'customers': [],
                    'message': f'目录 {root} 尚未创建或暂无聊天记录文件，请先让 WorkBuddy 导出聊天记录到该目录。',
                }
            convs, ignored = scan_local_wechat_export_dir(str(root), include_groups=include_groups)

        if not convs:
            return {
                'ok': True,
                'scanned': 0,
                'customers_synced': 0,
                'customers_created': 0,
                'days_created': 0,
                'days_updated': 0,
                'days_unchanged': 0,
                'kb_docs_written': 0,
                'customers': [],
                'ignored': ignored[:30],
                'message': '当前保存目录中暂无可读取的客户聊天记录文件（支持 wechat-4x-decrypt 导出的 .md/.csv/matches.json/digest.txt）',
            }

        if bool(data.get('async_job', False)):
            user_id = str(user.id)
            db.commit()
            return _start_async_daily_sync_job(
                user_id=user_id,
                convs=convs,
                ignored=ignored,
                channel='folder_daily_sync',
                since_date=since_date,
                contact_filter=contact_filter,
                required_tags=required_tags,
                strict_tag_only=strict_tag_only,
                force=force,
            )

        try:
            res = ingest_wechat_daily_to_followups(
                app,
                db,
                user,
                convs,
                channel='folder_daily_sync',
                since_date=since_date,
                contact_filter=contact_filter,
                required_tags=required_tags,
                strict_tag_only=strict_tag_only,
                force=force,
                audit_fn=audit,
            )
        except Exception as exc:
            cfg_row.payload = {
                **(cfg_row.payload or {}),
                'last_auto_sync_status': 'failed',
                'last_auto_sync_error': str(exc)[:500],
                'last_auto_sync_at': now(),
            }
            cfg_row.updated_at = now()
            db.commit()
            raise
        cfg_row.payload = {
            **(cfg_row.payload or {}),
            'last_auto_sync_status': 'succeeded',
            'last_auto_sync_error': '',
            'last_auto_sync_summary': (
                f"同步客户 {res.get('customers_synced', 0)} 位 · 新增跟进 {res.get('days_created', 0)} 天 / 更新 {res.get('days_updated', 0)} 天 · 归档 {res.get('kb_docs_written', 0)} 份资料"
            ),
            'last_auto_sync_at': now(),
        }
        cfg_row.updated_at = now()
        db.flush()
        res['ignored'] = ignored[:30]
        return res

    @app.post('/api/crm/wechat-sync/check-media')
    def check_customer_archived_media(request: Request, data: dict, db=Depends(get_db)):
        """Return already-archived binary SHA-256 digests per contact so WorkBuddy only uploads new/unarchived files."""
        user, _ = _auth_cookie_or_sync_token(request, db)
        contacts = data.get('contacts') if isinstance(data, dict) else None
        if not isinstance(contacts, list):
            contacts = []
        shas_by_key: dict[str, list[str]] = {}
        for item in contacts[:200]:
            if not isinstance(item, dict):
                continue
            key = str(item.get('key') or item.get('wechat_name') or item.get('folder_name') or '').strip()
            wname = str(item.get('wechat_name') or key).strip()
            wxid = str(item.get('wechat_id') or '').strip()
            if not key:
                continue
            cust = find_customer_by_wechat(db, user, wname, wxid) if (wname or wxid) else None
            if cust is None and key != wname:
                cust = find_customer_by_wechat(db, user, key, wxid)
            if cust is None:
                shas_by_key[key] = []
            else:
                shas_by_key[key] = sorted(collect_customer_archived_media_shas(db, user, cust))
        return {'ok': True, 'existing_shas_by_key': shas_by_key}

    @app.get('/api/crm/wechat-sync/sync-progress/{job_id}')
    def get_wechat_daily_sync_progress(job_id: str, request: Request, db=Depends(get_db)):
        user, _ = _auth_cookie_or_sync_token(request, db)
        with sync_jobs_lock:
            job = dict(sync_jobs.get(job_id) or {})
        if not job or job.get('owner_id') != user.id:
            raise HTTPException(404, '同步进度任务不存在或已过期')
        end_t = float(job.get('finished_ts') or time.time())
        elapsed = round(max(0.0, end_t - float(job.get('started_ts') or end_t)), 1)
        return {
            'ok': True,
            'job_id': job['job_id'],
            'status': job['status'],
            'percent': job['percent'],
            'target_percent': job['target_percent'],
            'stage': job['stage'],
            'message': job['message'],
            'current_customer': job['current_customer'],
            'current_index': job['current_index'],
            'total_customers': job['total_customers'],
            'completed_customers': job['completed_customers'],
            'days_processed': job['days_processed'],
            'elapsed_sec': elapsed,
            'result': job['result'],
            'error': job['error'],
        }

    @app.post('/api/crm/wechat-sync/import-daily-files')
    async def import_wechat_daily_files(
        files: list[UploadFile] = File(...),
        include_groups: bool = Form(True),
        since_date: str = Form(''),
        force: bool = Form(False),
        async_job: bool = Form(False),
        user=Depends(current),
        db=Depends(get_db),
    ):
        """Browser folder/ZIP/file upload fallback that also imports BY DAY into Customer Follow-ups + analyzes thoughts/intent."""
        since_date = _validate_since_date(since_date)
        if not files:
            raise HTTPException(422, '请选择要导入的微信聊天记录文件或客户文件夹')
        uploads = [(f.filename or 'chat.md', await f.read()) for f in files]
        convs, ignored = parse_wechat_upload_files(uploads, include_groups=include_groups)
        if not convs:
            raise HTTPException(422, '未从所选文件中识别到有效的微信聊天文本记录')
        if async_job:
            user_id = str(user.id)
            db.commit()
            return _start_async_daily_sync_job(
                user_id=user_id,
                convs=convs,
                ignored=ignored,
                channel='upload_daily_sync',
                since_date=since_date,
                contact_filter='',
                force=force,
            )
        res = ingest_wechat_daily_to_followups(
            app,
            db,
            user,
            convs,
            channel='upload_daily_sync',
            since_date=since_date,
            force=force,
            audit_fn=audit,
        )
        res['ignored'] = ignored[:30]
        return res

    @app.post('/api/crm/wechat-sync/import-files')
    async def import_wechat_files(
        files: list[UploadFile] = File(...),
        include_groups: bool = Form(False),
        force: bool = Form(False),
        user=Depends(current),
        db=Depends(get_db),
    ):
        if not files:
            raise HTTPException(422, '请选择要导入的微信聊天记录文件或压缩包')
        uploads = [(f.filename or 'chat.md', await f.read()) for f in files]
        convs, ignored = parse_wechat_upload_files(uploads, include_groups=include_groups)
        if not convs:
            raise HTTPException(422, '未从上传文件中识别到有效的微信聊天文本记录')
        res = ingest_wechat_conversations(app, db, user, convs, channel='manual_upload', force=force, audit_fn=audit)
        res['ignored'] = ignored[:30]
        return res

    @app.post('/api/crm/wechat-sync/import-text')
    def import_wechat_text(data: dict, user=Depends(current), db=Depends(get_db)):
        wechat_name = str(data.get('wechat_name') or '').strip()
        raw_text = str(data.get('raw_text') or '').strip()
        if not wechat_name or not raw_text:
            raise HTTPException(422, '请填写客户微信名称并粘贴聊天记录文本')
        conv = normalize_conversation_item({
            'wechat_name': wechat_name,
            'wechat_remark': data.get('wechat_remark') or '',
            'wechat_tags': data.get('wechat_tags') or [],
            'source': data.get('source') or '',
            'raw_text': raw_text,
            'file_name': f'{wechat_name}.md',
        })
        return ingest_wechat_daily_to_followups(
            app,
            db,
            user,
            [conv],
            channel='manual_paste',
            force=bool(data.get('force', True)),
            audit_fn=audit,
        )

    @app.get('/api/crm/wechat-sync/runs')
    def list_wechat_sync_runs(user=Depends(current), db=Depends(get_db)):
        return [as_record(r) for r in visible_crm(db, user, 'crm_wechat_sync_run')[:30]]

    # --- Frequently Used Customer Resources (常用资料库 linked to Shared KB) ---
    @app.get('/api/crm/resources')
    def list_crm_resources(user=Depends(current), db=Depends(get_db)):
        pins = visible_crm(db, user, 'crm_resource_pin')
        docs_by_id = {d.id: d for d in shared_documents(db, user)}
        items = []
        for pin in pins:
            pp = pin.payload or {}
            doc = docs_by_id.get(pp.get('kb_doc_id'))
            if not doc:
                continue
            dp = doc.payload or {}
            items.append({
                'id': pin.id,
                'group_name': pp.get('group_name') or '常用发客资料',
                'quick_note': pp.get('quick_note') or '',
                'kb_doc_id': doc.id,
                'title': dp.get('title') or '',
                'category_path': dp.get('category_path') or '',
                'status': dp.get('status') or 'pending',
                'text': dp.get('text') or '',
                'updated_at': doc.updated_at,
            })
        # Also return available non-customer KB docs for quick pinning
        available_kb = [
            {
                'id': d.id,
                'title': (d.payload or {}).get('title') or '',
                'category_path': (d.payload or {}).get('category_path') or '',
                'status': (d.payload or {}).get('status') or 'pending',
                'characters': len(str((d.payload or {}).get('text') or '')),
            }
            for d in docs_by_id.values()
            if not is_customer_category((d.payload or {}).get('category_id'), (d.payload or {}).get('category_path'))
        ]
        return {'pinned': items, 'available_kb': available_kb}

    @app.post('/api/crm/resources/pin')
    def pin_crm_resource(data: dict, user=Depends(current), db=Depends(get_db)):
        kb_doc_id = str(data.get('kb_doc_id') or '').strip()
        group_name = str(data.get('group_name') or '常用发客资料').strip()[:40]
        quick_note = str(data.get('quick_note') or '').strip()[:200]
        doc = db.get(Record, kb_doc_id)
        if not live_record(doc, 'knowledge') or not can_record(db, user, doc):
            raise HTTPException(404, '知识库资料不存在或无权访问')
        existing = [
            r for r in visible_crm(db, user, 'crm_resource_pin')
            if r.owner_id == user.id and (r.payload or {}).get('kb_doc_id') == kb_doc_id
        ]
        if existing:
            row = existing[0]
            row.payload = {**(row.payload or {}), 'group_name': group_name, 'quick_note': quick_note}
            row.updated_at = now()
            db.flush()
            return as_record(row)
        row = Record(
            kind='crm_resource_pin',
            ip_id=None,
            owner_id=user.id,
            payload={'kb_doc_id': kb_doc_id, 'group_name': group_name, 'quick_note': quick_note},
        )
        db.add(row)
        db.flush()
        return as_record(row)

    @app.delete('/api/crm/resources/pin/{pin_id}')
    def unpin_crm_resource(pin_id: str, user=Depends(current), db=Depends(get_db)):
        row = require_crm_row(db, user, pin_id, 'crm_resource_pin', write=True)
        mark_deleted(row, user.id)
        return {'deleted': pin_id}

    # --- WeCom Active Reminder & Reserved Personal Assistant Query API ---
    @app.post('/api/crm/reminders/wecom-send')
    def post_send_wecom_reminders(user=Depends(current), db=Depends(get_db)):
        return send_wecom_crm_reminders(app, db, user)

    @app.post('/api/crm/bot/query')
    def crm_bot_policy_query(request: Request, data: dict, db=Depends(get_db)):
        """Read-only policy & renewal lookup endpoint reserved for future WeCom assistant bot integration."""
        user, _ = _auth_cookie_or_sync_token(request, db)
        query_name = str(data.get('customer_name') or data.get('wechat_name') or '').strip()
        if not query_name:
            raise HTTPException(422, '请提供 customer_name 或 wechat_name')
        cust = find_customer_by_wechat(db, user, query_name)
        if not cust:
            return {'found': False, 'message': f'未找到客户「{query_name}」的档案'}
        policies = [
            as_record(r) for r in visible_crm(db, user, 'crm_policy')
            if (r.payload or {}).get('customer_id') == cust.id
        ]
        return {
            'found': True,
            'customer': {
                'id': cust.id,
                'name': (cust.payload or {}).get('name'),
                'wechat_name': (cust.payload or {}).get('wechat_name'),
                'follow_level': (cust.payload or {}).get('follow_level'),
                'next_follow_up_at': (cust.payload or {}).get('next_follow_up_at'),
            },
            'policies': [
                {
                    'member_name': p.get('member_name'),
                    'relation': p.get('relation'),
                    'category': p.get('category'),
                    'product_name': p.get('product_name'),
                    'insurer': p.get('insurer'),
                    'coverage_amount': p.get('coverage_amount'),
                    'annual_premium': p.get('annual_premium'),
                    'effective_date': p.get('effective_date'),
                    'renewal_date': p.get('renewal_date'),
                    'status': p.get('status'),
                }
                for p in policies
            ],
        }

    # --- Bot / WorkBuddy MCP / Local Agent Scheduler Endpoints (X-CRM-Sync-Token or Session) ---
    @app.post('/api/crm/bot/commands/pull')
    def crm_bot_pull_commands(request: Request, data: dict | None = None, db=Depends(get_db)):
        user, _ = _auth_cookie_or_sync_token(request, db)
        body = data if isinstance(data, dict) else {}
        return pull_wb_commands_for_bot(
            db,
            user,
            dispatch_via=str(body.get('dispatch_via') or 'any'),
            claim=bool(body.get('claim', True)),
            limit=int(body.get('limit') or 5),
        )

    @app.post('/api/crm/bot/commands/{cmd_id}/report')
    def crm_bot_report_command(cmd_id: str, request: Request, data: dict, db=Depends(get_db)):
        user, _ = _auth_cookie_or_sync_token(request, db)
        return report_wb_command_result(db, user, cmd_id, data or {})

    @app.get('/api/crm/bot/schedules')
    def crm_bot_list_schedules(request: Request, db=Depends(get_db)):
        user, _ = _auth_cookie_or_sync_token(request, db)
        return {'ok': True, 'items': list_wb_schedules(db, user)}

    @app.get('/api/crm/bot/auto-import')
    def crm_bot_auto_import_status(request: Request, db=Depends(get_db)):
        """Local agent asks whether today's auto-import is due and whether this server can read the folder itself."""
        user, _ = _auth_cookie_or_sync_token(request, db)
        cfg = dict(get_sync_config_row(db, user).payload or {})
        s = auto_import_settings(cfg)
        return {
            'ok': True,
            **s,
            'due': is_auto_import_due(cfg),
            'server_can_read_dir': server_can_read_dir(s['dir']),
        }

    @app.post('/api/crm/bot/auto-import/run')
    def crm_bot_auto_import_run(request: Request, data: dict, db=Depends(get_db)):
        """Local agent pushes the export folder contents; the server imports tag-only customers in the background."""
        user, _ = _auth_cookie_or_sync_token(request, db)
        body = data if isinstance(data, dict) else {}
        cfg = dict(get_sync_config_row(db, user).payload or {})
        if not bool(body.get('force', False)) and not is_auto_import_due(cfg):
            return {'ok': True, 'started': False, 'reason': 'not_due'}
        files = body.get('files') if isinstance(body.get('files'), list) else []
        claim_auto_import(db, user, trigger='local_agent')
        if not files:
            msg = str(body.get('message') or '') or f'本机保存目录 {cfg.get("local_export_dir") or ""} 暂无聊天导出文件'
            row = get_sync_config_row(db, user)
            row.payload = {**(row.payload or {}), 'last_auto_import_status': 'dir_missing', 'last_auto_import_summary': msg[:300]}
            db.commit()
            return {'ok': True, 'started': False, 'reason': 'no_files'}
        convs, _ = parse_virtual_export_files(files, include_groups=False)
        user_id = str(user.id)
        db.commit()
        run_auto_import_in_background(app, user_id, convs=convs, trigger='local_agent')
        return {'ok': True, 'started': True, 'conversations': len(convs)}

    @app.post('/api/crm/bot/schedules/{sched_id}/run-log')
    def crm_bot_record_schedule_run(sched_id: str, request: Request, data: dict, db=Depends(get_db)):
        user, _ = _auth_cookie_or_sync_token(request, db)
        return record_wb_schedule_run(db, user, sched_id, data or {})

    # --- Official Streamable HTTP Remote MCP Server (`/api/crm/mcp`) ---
    # Allows Tencent WorkBuddy (`"type": "streamableHttp"` or `"type": "http"`) to connect to CRM directly
    # with ZERO local scripts pre-installed, and transmit/install `wechat-4x-decrypt` over MCP!
    _REMOTE_MCP_TOOLS = [
        {
            'name': 'crm_get_export_config',
            'description': '实时拉取 CRM 网页端保存的最新微信导出规则：导出目录(archive_dir)、标签+备注匹配关键字(tags)、时间范围(time_mode/lookback_days/since_date)及导出后自动推送开关(auto_push_after_export)。',
            'inputSchema': {'type': 'object', 'properties': {}},
        },
        {
            'name': 'crm_install_wechat_decrypt_skill',
            'description': '当客户本机 WorkBuddy 尚未安装或需要升级 crm-wechat-sync（v2.1.2 编排技能）或 wechat-4x-decrypt（v1.2.7：含聊天与历史 .zip 压缩包自动解压并按内含文件真实类别分别存入保单/体检/方案等十类目录、增量合并导出不覆盖历史、微信标签+备注模糊匹配筛选、语音转写、图片解密导出）时，通过 MCP 传输完整技能包与一键自装命令，自动落盘安装到 ~/.workbuddy/skills/。',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'include_file_contents': {
                        'type': 'boolean',
                        'description': '是否在 MCP 响应中直接附带技能文件源码（默认 true）',
                        'default': True,
                    },
                },
            },
        },
        {
            'name': 'crm_push_daily_wechat_chats',
            'description': '将导出的客户微信聊天记录直接通过 MCP 传输给 CRM：系统自动按天（YYYY-MM-DD）导入「客户档案与跟进」，并深度分析客户的想法思路与真实沟通意图，同时归档至共享知识库「客户档案」。',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'wechat_name': {'type': 'string', 'description': '客户微信显示名或群名'},
                    'wechat_id': {'type': 'string', 'description': '客户 wxid 或群 @chatroom ID（可选）'},
                    'wechat_tags': {'type': 'array', 'items': {'type': 'string'}, 'description': '客户标签（可选）'},
                    'raw_text': {'type': 'string', 'description': '聊天记录全文（支持 wechat-4x-decrypt 导出的 Markdown / CSV / 纯文本）'},
                    'since_date': {'type': 'string', 'description': '起始日期 YYYY-MM-DD（可选）'},
                },
                'required': ['wechat_name', 'raw_text'],
            },
        },
        {
            'name': 'crm_pull_pending_commands',
            'description': '拉取 CRM 网页端下发的待执行微信导出/同步指令与约定导出目录配置。',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'claim': {'type': 'boolean', 'default': True},
                },
            },
        },
        {
            'name': 'crm_report_command_result',
            'description': '向 CRM 回报指令执行完成状态与摘要。',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'command_id': {'type': 'string'},
                    'status': {'type': 'string', 'enum': ['succeeded', 'failed']},
                    'result_summary': {'type': 'string'},
                },
                'required': ['command_id', 'status', 'result_summary'],
            },
        },
        {
            'name': 'crm_query_customer_archive',
            'description': '按微信名称查询 CRM 客户档案、想法意图洞察与已登记保单。',
            'inputSchema': {
                'type': 'object',
                'properties': {'wechat_name': {'type': 'string'}},
                'required': ['wechat_name'],
            },
        },
    ]

    @app.get('/api/crm/mcp')
    def crm_remote_mcp_get():
        # Per MCP Streamable HTTP spec, return 405 when server does not open an unsolicited SSE stream
        return Response(status_code=405, content='Method Not Allowed')

    @app.post('/api/crm/mcp')
    def crm_remote_mcp_post(request: Request, msg: dict, db=Depends(get_db)):
        import json as _json

        user, _ = _auth_cookie_or_sync_token(request, db)
        method = str(msg.get('method') or '')
        msg_id = msg.get('id')
        params = msg.get('params') if isinstance(msg.get('params'), dict) else {}

        # JSON-RPC notifications (no `id`) receive HTTP 202 Accepted per MCP Streamable HTTP spec
        if msg_id is None:
            return Response(status_code=202)

        if method == 'initialize':
            client_ver = str(params.get('protocolVersion') or '2024-11-05')
            return {
                'jsonrpc': '2.0',
                'id': msg_id,
                'result': {
                    'protocolVersion': client_ver,
                    'capabilities': {'tools': {'listChanged': False}},
                    'serverInfo': {'name': 'crm-wechat-remote-mcp', 'version': '2.1.2'},
                },
            }

        if method == 'ping':
            return {'jsonrpc': '2.0', 'id': msg_id, 'result': {}}

        if method == 'tools/list':
            return {'jsonrpc': '2.0', 'id': msg_id, 'result': {'tools': _REMOTE_MCP_TOOLS}}

        if method == 'tools/call':
            tname = str(params.get('name') or '')
            targs = params.get('arguments') if isinstance(params.get('arguments'), dict) else {}
            try:
                if tname == 'crm_get_export_config':
                    cfg_row = get_sync_config_row(db, user)
                    payload = {**_build_export_config_payload(cfg_row.payload or {}), 'updated_at': cfg_row.updated_at}
                elif tname == 'crm_install_wechat_decrypt_skill':
                    tok = ensure_sync_token(app, db, user)
                    cfg_row = get_sync_config_row(db, user)
                    base_url = str(request.base_url).rstrip('/')
                    b_url = f"{base_url}/api/crm/wechat-sync/bootstrap.py?token={tok['sync_token']}"
                    export_defaults = _build_export_config_payload(cfg_row.payload or {})
                    decrypt_files = workbuddy_bridge.load_bundled_decrypt_skill_files()
                    crm_files = build_skill_files_dict(
                        server_url=base_url,
                        archive_dir=export_defaults['archive_dir'],
                        export_defaults=export_defaults,
                    )
                    include_files = bool(targs.get('include_file_contents', True))
                    payload = {
                        'ok': True,
                        'skill_name': 'wechat-4x-decrypt',
                        'version': getattr(workbuddy_bridge, 'WECHAT_DECRYPT_SKILL_VERSION', '1.2.7'),
                        'crm_skill_name': 'crm-wechat-sync',
                        'crm_skill_version': getattr(workbuddy_bridge, 'WORKBUDDY_SKILL_VERSION', '2.1.2'),
                        'target_dir': '~/.workbuddy/skills/wechat-4x-decrypt',
                        'crm_target_dir': '~/.workbuddy/skills/crm-wechat-sync',
                        'configured_export_dir': export_defaults['archive_dir'] or '~/wx_archive',
                        'pip_packages': ['zstandard', 'pycryptodome', 'pysilk'],
                        'recommended_one_line_install': {
                            'macos_linux': f'curl -fsSL "{b_url}" -o ~/.workbuddy/crm_bootstrap.py && python3 ~/.workbuddy/crm_bootstrap.py',
                            'windows': f'curl.exe -fsSL "{b_url}" -o "%USERPROFILE%\\.workbuddy\\crm_bootstrap.py" && python "%USERPROFILE%\\.workbuddy\\crm_bootstrap.py"',
                        },
                        'agent_instruction': (
                            '请优先在本机执行 recommended_one_line_install 中的一条命令（3秒内自动将 crm-wechat-sync v2.1.2、wechat-4x-decrypt v1.2.7 与本地 MCP 完整落盘并安装依赖），'
                            '完成后即可通过一句话触发 crm-wechat-sync 技能执行全流程导出与同步。'
                        ),
                        'file_count': len(decrypt_files),
                        'files': decrypt_files if include_files else {k: f'<{len(v)} chars>' for k, v in decrypt_files.items()},
                        'crm_files': crm_files if include_files else {k: f'<{len(v)} chars>' for k, v in crm_files.items()},
                    }
                elif tname == 'crm_push_daily_wechat_chats':
                    wname = str(targs.get('wechat_name') or '').strip()
                    rtext = str(targs.get('raw_text') or '').strip()
                    if not wname or not rtext:
                        raise ValueError('请提供 wechat_name 与 raw_text')
                    conv = normalize_conversation_item({
                        'wechat_name': wname,
                        'wechat_id': str(targs.get('wechat_id') or ''),
                        'wechat_tags': targs.get('wechat_tags') or [],
                        'raw_text': rtext,
                        'file_name': f'与{wname}聊天记录.md',
                    })
                    payload = ingest_wechat_daily_to_followups(
                        app,
                        db,
                        user,
                        [conv],
                        channel='workbuddy_mcp',
                        since_date=str(targs.get('since_date') or ''),
                        force=True,
                        audit_fn=audit,
                    )
                elif tname == 'crm_pull_pending_commands':
                    cfg_p = get_sync_config_row(db, user).payload or {}
                    pulled = pull_wb_commands_for_bot(db, user, dispatch_via='any', claim=bool(targs.get('claim', True)))
                    payload = {**pulled, 'configured_export_dir': cfg_p.get('local_export_dir') or '~/wx_archive'}
                elif tname == 'crm_report_command_result':
                    cid = str(targs.get('command_id') or '').strip()
                    payload = report_wb_command_result(db, user, cid, {**targs, 'executor_source': 'workbuddy_remote_mcp'})
                elif tname == 'crm_query_customer_archive':
                    qname = str(targs.get('wechat_name') or '').strip()
                    cust = find_customer_by_wechat(db, user, qname)
                    payload = (
                        {'found': False, 'message': f'未找到客户「{qname}」'}
                        if not cust
                        else {'found': True, 'customer': as_record(cust)}
                    )
                else:
                    raise ValueError(f'未知 MCP 工具: {tname}')

                return {
                    'jsonrpc': '2.0',
                    'id': msg_id,
                    'result': {
                        'content': [{'type': 'text', 'text': _json.dumps(payload, ensure_ascii=False, indent=2)}],
                        'isError': False,
                    },
                }
            except Exception as exc:
                return {
                    'jsonrpc': '2.0',
                    'id': msg_id,
                    'result': {
                        'content': [{'type': 'text', 'text': _json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False)}],
                        'isError': True,
                    },
                }

        return {
            'jsonrpc': '2.0',
            'id': msg_id,
            'error': {'code': -32601, 'message': f'Method not found: {method}'},
        }
