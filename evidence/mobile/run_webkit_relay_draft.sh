#!/usr/bin/env bash
# Opt-in fixture only. No package installation or display/host network fallback.
set -euo pipefail
cd "$(dirname -- "$0")/../.."
fixture_python=python3
case "${1:-relay-draft}" in
  phone-next-check-feedback) module=evidence.mobile.test_phone_next_check_feedback_webkit ;;
  attachment-followup-excerpt) module=evidence.browser.check_attachment_followup_excerpt_webkit ;;
  enrolled-history) module=evidence.mobile.test_enrolled_history_reader_webkit ;;
  enrolled-readiness) module=evidence.mobile.test_enrolled_readiness_presenter_webkit ;;
  enrolled-native-browser) module=evidence.mobile.test_enrolled_native_browser_webkit ;;
  enrolled-invite-detach) module=evidence.mobile.test_enrolled_invite_detach ;;
  phone-unsent-editing-range) module=evidence.mobile.test_phone_unsent_editing_range_webkit ;;
  phone-pending-reading) module=evidence.mobile.test_phone_pending_reading_webkit ;;
  phone-upload-correction) module=evidence.mobile.test_phone_upload_correction_webkit ;;
  phone-replace-slot) module=evidence.mobile.test_phone_replace_slot_webkit ;;
  phone-restore-slot-order) module=evidence.mobile.test_phone_restore_slot_order_webkit ;;
  phone-correct-selected-slot) module=evidence.mobile.test_phone_correct_slot_webkit ;;
  phone-return-read-focus) module=evidence.mobile.test_phone_return_read_focus_webkit ;;
  phone-long-reply-jump) module=evidence.mobile.test_phone_long_reply_jump_webkit ;;
  phone-reference-reading) module=evidence.mobile.test_phone_reference_reading_webkit ;;
  phone-connection-layout) module=evidence.mobile.test_phone_connection_layout_webkit ;;
  pair-install-readiness) module=evidence.mobile.test_pair_install_readiness_webkit ;;
  pair-text-size) module=evidence.mobile.test_pair_text_size_webkit ;;
  phone-attachment-selection-error) module=evidence.mobile.test_phone_selection_error_webkit ;;
  phone-invalid-character) module=evidence.mobile.test_phone_invalid_character_webkit ;;
  phone-unreadable-reply) module=evidence.mobile.test_phone_unreadable_reply_webkit ;;
  phone-blank-paste) module=evidence.mobile.test_phone_blank_paste_webkit ;;
  phone-ime-budget) module=evidence.mobile.test_phone_ime_budget_webkit ;;
  draft-excess-selection) module=evidence.mobile.test_phone_draft_excess_selection_webkit ;;
  phone-draft-direction) module=evidence.mobile.test_phone_draft_direction_webkit ;;
  phone-bidi-paragraphs) module=evidence.mobile.test_phone_bidi_paragraphs_webkit ;;
  phone-preferred-text-size) module=evidence.mobile.test_phone_preferred_text_size_webkit ;;
  recent-history-position) module=evidence.mobile.test_phone_recent_history_position_webkit ;;
  phone-history-speaker) module=evidence.mobile.test_phone_history_speaker_webkit ;;
  phone-history-selection) module=evidence.mobile.test_phone_history_selection_webkit ;;
  resume-selection-correction) module=evidence.browser.check_resume_selection_correction_webkit ;;
  chat-resume-action-focus) module=evidence.browser.check_chat_resume_action_focus_webkit ;;
  recent-history-reader) module=evidence.mobile.test_recent_history_reader_webkit ;;
  workbench-source-reading-intent) module=evidence.browser.check_workbench_source_reading_intent_webkit ;;
  workbench-source-locator-handoff) module=evidence.browser.check_workbench_source_locator_handoff_webkit ;;
  workbench-copied-location) module=evidence.browser.check_copied_original_location_webkit ;;
  workbench-fragment-destination) module=evidence.browser.check_workbench_fragment_destination_webkit ;;
  manual-relation-exact-keys) module=evidence.browser.check_manual_relation_exact_keys_webkit; fixture_python="$(type -P python3)" ;;
  workbench-full-instruction) module=evidence.browser.check_workbench_full_instruction_webkit ;;
  word-refinement-exact-label) module=evidence.browser.check_word_refinement_exact_label_webkit ;;
  word-refinement-quoted-label) module=evidence.browser.check_word_refinement_quoted_label_webkit ;;
  word-preview-field-correction) module=evidence.browser.check_word_preview_field_correction_webkit ;;
  word-refinement-pasted-pair) module=evidence.browser.check_word_refinement_pasted_pair_webkit ;;
  workbench-word-draft-return) module=evidence.browser.check_workbench_word_draft_return_webkit ;;
  workbench-word-withheld-focus) module=evidence.browser.check_workbench_word_withheld_focus_webkit ;;
  workbench-unanswered-history) module=evidence.browser.check_workbench_unanswered_history_webkit ;;
  workbench-mixed-withheld) module=evidence.browser.check_workbench_mixed_withheld_webkit ;;
  mixed-comparison-status) module=evidence.browser.check_mixed_comparison_status_webkit ;;
  recurring-duplicate-identity) module=evidence.browser.check_recurring_duplicate_identity_webkit ;;
  recurring-receipt-identity) module=evidence.browser.check_recurring_receipt_identity_webkit ;;
  recurring-keep-focus) module=evidence.browser.check_recurring_keep_focus_webkit ;;
  recurring-resume-cue) module=evidence.browser.check_recurring_resume_cue_webkit ;;
  recurring-exact-text) module=evidence.browser.check_recurring_exact_text_webkit ;;
  recurring-multiline-correction) module=evidence.browser.check_recurring_multiline_correction_webkit ;;
  recurring-readability) module=evidence.browser.check_recurring_readability_webkit ;;
  recurring-status-uncertain) module=evidence.browser.check_recurring_status_uncertain_webkit ;;
  combined-reminder-independence) module=evidence.browser.check_combined_reminder_independence_webkit ;;
  recurring-consecutive) module=evidence.browser.check_recurring_consecutive_webkit ;;
  recurring-chat-prefill) module=evidence.browser.check_recurring_chat_prefill_webkit ;;
  phone-history-handoff) module=evidence.browser.check_phone_history_handoff_webkit ;;
  inline-source-draft) module=evidence.browser.check_inline_source_draft_webkit ;;
  inline-source-visibility) module=evidence.browser.check_inline_source_visibility_webkit ;;
  inline-received-manifest) module=evidence.browser.check_inline_received_manifest_webkit ;;
  inline-receipt-source-combined) module=evidence.browser.check_inline_receipt_source_combined_webkit ;;
  inline-result-sibling) module=evidence.browser.check_inline_result_sibling_webkit ;;
  chat-withheld-disposition) module=evidence.browser.check_chat_withheld_disposition_webkit ;;
  inline-evidence-refresh) module=evidence.browser.check_inline_evidence_refresh_webkit ;;
  reconciled-turn-wire) module=evidence.browser.check_reconciled_turn_wire_webkit ;;
  first-offline-edit-identity) module=evidence.browser.check_first_offline_edit_identity_webkit ;;
  chat-draft-viewport) module=evidence.browser.check_chat_draft_viewport_webkit ;;
  chat-paragraph-direction) module=evidence.browser.check_chat_paragraph_direction_webkit ;;
  thread-handoff-tail) module=evidence.browser.check_thread_handoff_tail_webkit ;;
  thread-reader-focus) module=evidence.browser.check_thread_reader_focus_webkit ;;
  thread-finder) module=evidence.browser.check_thread_finder_webkit ;;
  thread-create-reading-focus) module=evidence.browser.check_thread_create_reading_focus_webkit ;;
  thread-exact-title) module=evidence.browser.check_thread_exact_title_webkit ;;
  chat-title-selection) module=evidence.browser.check_chat_title_selection_webkit ;;
  thread-list-clock-cost) module=evidence.browser.check_thread_list_clock_cost_webkit ;;
  first-overview-reconnect) module=evidence.browser.check_first_overview_reconnect_webkit ;;
  first-run-composer) module=evidence.browser.check_first_run_composer_webkit ;;
  thread-visible-identity) module=evidence.browser.check_thread_visible_identity_webkit ;;
  separate-text-exact-paste) module=evidence.browser.check_separate_text_exact_paste_webkit ;;
  staged-instruction-range) module=evidence.browser.check_staged_instruction_range_webkit ;;
  chat-compose-identity) module=evidence.browser.check_chat_compose_identity_webkit ;;
  live-conversation) module=evidence.browser.check_live_conversation_webkit ;;
  history-check-overlap) module=evidence.browser.check_history_check_overlap_webkit ;;
  tracked-prompt-reading) module=evidence.browser.check_tracked_prompt_reading_webkit ;;
  desktop-transcript-selection) module=evidence.browser.check_transcript_selection_webkit ;;
  history-reader-return) module=evidence.browser.check_history_reader_return_webkit ;;
  history-arrival-jump) module=evidence.browser.check_history_arrival_jump_webkit ;;
  history-selection-epoch) module=evidence.browser.check_history_selection_epoch_webkit ;;
  workbench-create-late-edit) module=evidence.browser.check_workbench_create_late_edit_webkit ;;
  workbench-create-count) module=evidence.browser.check_workbench_create_count_webkit ;;
  workbench-create-receipt) module=evidence.browser.check_workbench_create_receipt_webkit ;;
  workbench-export-receipt) module=evidence.browser.check_workbench_export_receipt_webkit ;;
  workbench-batch-reopen) module=evidence.browser.check_workbench_batch_reopen_webkit ;;
  workbench-received-file-selection) module=evidence.browser.check_workbench_received_file_selection_webkit ;;
  result-keyboard) module=evidence.browser.check_workbench_result_keyboard_webkit ;;
  result-switch) module=evidence.browser.check_workbench_result_switch_webkit ;;
  result-jump) module=evidence.browser.check_workbench_result_jump_webkit ;;
  result-record-return) module=evidence.browser.check_workbench_result_return_webkit ;;
  relation-followup-return) module=evidence.browser.check_relation_followup_return_webkit ;;
  mobile-task-record) module=evidence.browser.check_workbench_mobile_record_webkit ;;
  workbench-filter-churn) module=evidence.browser.check_workbench_filter_churn_webkit ;;
  workbench-task-finder) module=evidence.browser.check_workbench_task_finder_webkit ;;
  workbench-search-paste) module=evidence.browser.check_workbench_search_paste_webkit ;;
  workbench-filename-finder) module=evidence.browser.check_workbench_filename_finder_webkit ;;
  workbench-matched-names) module=evidence.browser.check_workbench_matched_names_webkit ;;
  workbench-current-record) module=evidence.browser.check_workbench_current_record_webkit ;;
  workbench-source-slot-labels) module=evidence.browser.check_workbench_source_slot_labels_webkit ;;
  memory-receipt-deadline) module=evidence.browser.check_memory_receipt_deadline_webkit ;;
  memory-duplicate-cards) module=evidence.browser.check_memory_duplicate_cards_webkit ;;
  memory-list-reader) module=evidence.browser.check_memory_list_reader_webkit ;;
  memory-saved-row-focus) module=evidence.browser.check_memory_saved_row_focus_webkit ;;
  memory-browse-entry) module=evidence.browser.check_memory_browse_entry_webkit ;;
  memory-create-exact-paste) module=evidence.browser.check_memory_create_exact_paste_webkit ;;
  memory-lookup-exact-input) module=evidence.browser.check_memory_lookup_exact_input_webkit ;;
  memory-copied-label) module=evidence.browser.check_memory_copied_label_webkit ;;
  memory-line-search) module=evidence.browser.check_memory_line_search_webkit ;;
  memory-new-filter-position) module=evidence.browser.check_memory_new_filter_position_webkit ;;
  alert-list-reader) module=evidence.browser.check_alert_list_reader_webkit ;;
  alert-twin-targets) module=evidence.browser.check_alert_twin_targets_webkit ;;
  alert-record-return) module=evidence.browser.check_alert_record_return_webkit ;;
  memory-edit-correction) module=evidence.browser.check_memory_edit_correction_webkit ;;
  memory-filter-draft) module=evidence.browser.check_memory_filter_draft_webkit ;;
  memory-edit-identity) module=evidence.browser.check_memory_edit_identity_webkit ;;
  memory-pending-edit) module=evidence.browser.check_memory_pending_edit_webkit ;;
  memory-live-correction) module=evidence.browser.check_memory_live_correction_webkit ;;
  memory-multiline) module=evidence.browser.check_memory_multiline_webkit ;;
  memory-create-lines) module=evidence.browser.check_memory_create_lines_webkit ;;
  memory-reconcile-identity) module=evidence.browser.check_memory_reconcile_identity_webkit ;;
  memory-create-once) module=evidence.browser.check_memory_create_once_webkit ;;
  followup-create-receipt) module=evidence.browser.check_followup_create_receipt_webkit ;;
  followup-completion-plan) module=evidence.browser.check_followup_completion_plan_webkit ;;
  followup-plan-status) module=evidence.browser.check_followup_plan_status_webkit ;;
  followup-completion-pending) module=evidence.browser.check_followup_completion_pending_webkit ;;
  followup-completion-disclosure) module=evidence.browser.check_followup_completion_disclosure_webkit ;;
  followup-epoch) module=evidence.browser.check_followup_epoch_webkit ;;
  followup-create-epoch) module=evidence.browser.check_followup_create_epoch_webkit ;;
  followup-count-recovery) module=evidence.browser.check_followup_count_recovery_webkit ;;
  followup-clip-correction) module=evidence.browser.check_followup_clip_correction_webkit ;;
  followup-unicode-boundary) module=evidence.browser.check_followup_unicode_boundary_webkit ;;
  reminder-exact-paste) module=evidence.browser.check_reminder_exact_paste_webkit ;;
  followup-form-error) module=evidence.browser.check_followup_form_error_webkit ;;
  followup-linked-reminder) module=evidence.browser.check_followup_linked_reminder_webkit ;;
  followup-plan-roundtrip) module=evidence.browser.check_followup_plan_roundtrip_webkit ;;
  followup-navigation-focus) module=evidence.browser.check_followup_navigation_focus_webkit ;;
  followup-done-clock) module=evidence.browser.check_followup_done_clock_webkit ;;
  followup-draft-visit) module=evidence.browser.check_followup_draft_visit_webkit ;;
  reminder-create-receipt) module=evidence.browser.check_reminder_create_receipt_webkit ;;
  reminder-create-epoch) module=evidence.browser.check_reminder_create_epoch_webkit ;;
  legacy-create-pointer) module=evidence.browser.check_legacy_create_pointer_webkit ;;
  reminder-local-time) module=evidence.browser.check_reminder_local_time_webkit ;;
  reminder-twin-labels) module=evidence.browser.check_reminder_twin_labels_webkit ;;
  reminder-row-times) module=evidence.browser.check_reminder_row_times_webkit ;;
  reminder-plan-reader) module=evidence.browser.check_reminder_plan_reader_webkit ;;
  reminder-keyboard-focus) module=evidence.browser.check_reminder_keyboard_focus_webkit ;;
  reminder-form-error) module=evidence.browser.check_reminder_form_error_webkit ;;
  next-reminder-jump) module=evidence.browser.check_next_reminder_jump_webkit ;;
  next-reminder) module=evidence.browser.check_next_reminder_webkit ;;
  reminder-cancel-receipt) module=evidence.browser.check_reminder_cancel_receipt_webkit ;;
  reminder-cancel-epoch) module=evidence.browser.check_reminder_cancel_epoch_webkit ;;
  task-link-exact-preview) module=evidence.browser.check_task_link_exact_preview_webkit ;;
  task-link-receipt) module=evidence.browser.check_task_link_receipt_webkit ;;
  thread-navigation-focus) module=evidence.browser.check_thread_navigation_focus_webkit ;;
  task-notice-identity) module=evidence.browser.check_task_notice_identity_webkit ;;
  alert-conversation-intent) module=evidence.browser.check_alert_conversation_intent_webkit ;;
  alert-history-generation) module=evidence.browser.check_alert_history_generation_webkit ;;
  due-notification-epoch) module=evidence.browser.check_due_notification_epoch_webkit ;;
  late-notice-clock) module=evidence.browser.check_late_notice_clock_webkit ;;
  alert-plan-epoch) module=evidence.browser.check_alert_plan_epoch_webkit ;;
  first-create-binding) module=evidence.browser.check_first_create_binding_webkit ;;
  first-draft-destination) module=evidence.browser.check_first_draft_destination_webkit ;;
  review-editor-identity) module=evidence.browser.check_review_editor_identity_webkit ;;
  review-title-correction) module=evidence.browser.check_review_title_correction_webkit ;;
  review-body-paste) module=evidence.browser.check_review_body_paste_webkit ;;
  review-create-receipt) module=evidence.browser.check_create_review_receipt_webkit ;;
  review-create-epoch) module=evidence.browser.check_review_create_epoch_webkit ;;
  review-id-identity) module=evidence.browser.check_review_id_identity_webkit ;;
  preflight-deadline) module=evidence.browser.check_preflight_deadline_webkit ;;
  rejected-preview-race) module=evidence.browser.check_rejected_preflight_race_webkit ;;
  word-download-names) module=evidence.browser.check_word_download_names_webkit ;;
  word-delivery-focus) module=evidence.browser.check_word_delivery_focus_webkit ;;
  word-delivery-return) module=evidence.browser.check_word_delivery_return_webkit ;;
  word-queue-receipt) module=evidence.browser.check_word_queue_receipt_webkit ;;
  word-table-source) module=evidence.browser.check_word_table_source_webkit ;;
  workbench-unadded-pick) module=evidence.browser.check_workbench_unadded_pick_webkit ;;
  workbench-selection-formats) module=evidence.browser.check_workbench_selection_formats_webkit ;;
  upload-resume) module=evidence.browser.check_upload_resume_webkit ;;
  upload-pending) module=evidence.browser.check_upload_pending_webkit ;;
  relay-draft) module=evidence.mobile.run_webkit_relay_draft ;;
  relay-ack-recovery) module=evidence.mobile.test_relay_ack_recovery_webkit ;;
  matching-originals) module=evidence.mobile.test_matching_originals_webkit ;;
  expired-followup) module=evidence.mobile.test_expired_followup_webkit ;;
  fresh-followup) module=evidence.mobile.test_fresh_followup_webkit ;;
  first-draft-return) module=evidence.mobile.test_first_draft_return_webkit ;;
  pair-recovery-navigation) module=evidence.mobile.test_pair_recovery_navigation_webkit ;;
  paired-device-keyboard) module=evidence.mobile.test_paired_device_keyboard_webkit ;;
  pair-approved-withdraw) module=evidence.mobile.test_pair_approved_withdraw_webkit ;;
  attachment-read-retry) module=evidence.mobile.test_attachment_read_retry_webkit ;;
  phone-result-put-away) module=evidence.mobile.test_phone_result_put_away_webkit ;;
  phone-attachment-outcomes) module=evidence.mobile.test_phone_attachment_outcomes_webkit ;;
  attachment-literal-reader) module=evidence.mobile.test_phone_attachment_literal_webkit ;;
  attachment-result-freshness) module=evidence.mobile.test_attachment_result_freshness_webkit ;;
  attachment-result-keyboard) module=evidence.mobile.test_attachment_result_keyboard_webkit ;;
  private-pick) module=evidence.desktop.check_recovery_picker_witness ;;
  native-long-proposal) module=evidence.desktop.check_native_long_proposal_layout ;;
  current-ordinary-boundary) module=evidence.desktop.check_current_ordinary_storage_boundary ;;
  supplied-text-reader) module=test_macos_archive_supplied_text_view_candidate ;;
  chat-invisible-first) module=evidence.browser.check_chat_invisible_first_webkit ;;
  direct-chat-receipt) module=evidence.browser.check_direct_chat_receipt_webkit ;;
  pending-offline-receipt) module=evidence.browser.check_pending_offline_receipt_webkit ;;
  new-draft-range) module=evidence.browser.check_new_draft_range_webkit ;;
  first-unbound-draft) module=evidence.browser.check_new_unbound_draft_webkit ;;
  relation-compare-scope) module=evidence.browser.check_relation_compare_scope_webkit ;;
  relation-followup-exact-entity) module=evidence.browser.check_relation_followup_exact_entity_webkit; fixture_python="$(type -P python3)" ;;
  relation-word-compare) module=evidence.browser.check_relation_word_comparison_webkit; fixture_python="$(type -P python3)" ;;
  relation-followup-copy) module=evidence.browser.check_relation_followup_copy_webkit ;;
  relation-followup-chat) module=evidence.browser.check_relation_followup_webkit ;;
  relation-compare-chat) module=evidence.browser.check_relation_comparison_webkit ;;
  chat-file-drop) module=evidence.browser.check_chat_file_drop_webkit ;;
  chat-zoom-reading) module=evidence.browser.check_chat_zoom_reading_webkit ;;
  staged-file-labels) module=evidence.browser.check_staged_file_labels_webkit ;;
  chat-file-selection-feedback) module=evidence.browser.check_chat_file_selection_feedback_webkit ;;
  local-unreadable-original) module=evidence.browser.check_local_unreadable_attachment_webkit ;;
  text-filter-hint) module=evidence.browser.check_text_filter_hint_webkit ;;
  manual-relation-entry) module=evidence.browser.check_manual_relation_entry_webkit; fixture_python="$(type -P python3)" ;;
  relation-plan-correction) module=evidence.browser.check_relation_plan_correction_webkit ;;
  relation-plan-chat) module=evidence.browser.check_relation_plan_webkit ;;
  relation-plan-stale) module=evidence.browser.check_relation_plan_stale_webkit ;;
  row-relation-chat) module=evidence.browser.check_row_relation_chat_webkit ;;
  mixed-field-composer) module=evidence.browser.check_mixed_field_composer_webkit ;;
  attachment-history-recovery) module=evidence.browser.check_attachment_history_recovery_webkit ;;
  chat-resume-slots) module=evidence.browser.check_resume_slots_webkit ;;
  chat-resume-word-refusal) module=evidence.browser.check_resume_word_refusal_webkit ;;
  chat-resume-other-client) module=evidence.browser.check_chat_resume_other_client_webkit ;;
  workbench-launch-drafts) module=evidence.browser.check_workbench_launch_drafts_webkit ;;
  chat-paste-boundary) module=evidence.browser.check_chat_paste_boundary_webkit ;;
  chat-ime-receipt) module=evidence.browser.check_chat_ime_receipt_webkit ;;
  first-offline-ime) module=evidence.browser.check_first_offline_ime_webkit ;;
  draft-decision-epoch) module=evidence.browser.check_draft_decision_epoch_webkit ;;
  action-decision-epoch) module=evidence.browser.check_action_decision_epoch_webkit ;;
  review-pointer-other-scope) module=evidence.browser.check_review_pointer_other_scope_webkit ;;
  memory-mutation-epoch) module=evidence.browser.check_memory_mutation_epoch_webkit ;;
  first-offline-web) module=evidence.browser.check_first_offline_webkit ;;
  offline-first-turn) module=evidence.browser.measure_offline_first_turn_webkit ;;
  manual-create-fault) module=evidence.browser.check_manual_create_fault_webkit ;;
  slow-create-receipt) module=evidence.browser.check_slow_create_receipt_webkit ;;
  mixed-count-card) module=evidence.browser.check_mixed_count_card_webkit ;;
  mixed-numeric-card) module=evidence.browser.check_mixed_numeric_card_webkit ;;
  numeric-word-source) module=evidence.browser.check_numeric_word_source_webkit ;;
  numeric-xlsx-source) module=evidence.browser.check_numeric_xlsx_source_webkit ;;
  inline-numeric-xlsx) module=evidence.browser.check_inline_numeric_xlsx_webkit ;;
  duration-source) module=evidence.browser.check_duration_source_webkit ;;
  inline-excel-identity) module=evidence.browser.check_inline_excel_identity_webkit ;;
  mixed-field-values) module=evidence.browser.check_mixed_field_values_webkit ;;
  mixed-single-field-values) module=evidence.browser.check_mixed_single_field_values_webkit ;;
  mixed-field-inventory) module=evidence.browser.check_mixed_field_inventory_webkit ;;
  partial-field-xlsx-source) module=evidence.browser.check_partial_field_value_source_webkit ;;
  # This fixture generates a fresh stock Word original; keep the caller's
  # installed Python executable, not its environment. Other aliases are unchanged.
  complete-field-word-source) module=evidence.browser.check_complete_word_field_webkit; fixture_python="$(type -P python3)" ;;
  word-row-choice-race) module=evidence.browser.check_word_row_choice_race_webkit; fixture_python="$(type -P python3)" ;;
  *) echo 'expected rejected-preview-race, preflight-deadline, relay-draft, matching-originals, expired-followup, attachment-read-retry offline-first-turn , pending-offline-receipt or review-create-receipt' >&2; exit 2 ;;
esac
exec env -i DOT_WEBKIT_FIXTURE="$module" DOT_WEBKIT_FIXTURE_PYTHON="$fixture_python" PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" LC_ALL=C.UTF-8 \
  DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)" \
  DOT_TEST_PARENT_MNTNS="$(readlink /proc/self/ns/mnt)" \
  timeout --kill-after=5 90 unshare -Urnm bash -se <<'PRIVATE'
set -euo pipefail
umask 077
ulimit -c 0
[[ "$(readlink /proc/self/ns/net)" != "$DOT_TEST_PARENT_NETNS" &&
   "$(readlink /proc/self/ns/mnt)" != "$DOT_TEST_PARENT_MNTNS" ]]
PYTHONPATH="$PWD" python3 -sB evidence/local-model/qwen_pinned_compare.py --prepare-loopback
mount --make-rprivate /
exec 9<"$PWD"
mount -t tmpfs -o mode=1777 tmpfs /tmp
mkdir -p /tmp/source /tmp/home /tmp/runtime /tmp/.X11-unix
chmod 1777 /tmp/.X11-unix
mount --no-canonicalize --bind "/proc/$$/fd/9" /tmp/source
mount -o remount,bind,ro /tmp/source
cd /tmp/source
exec 9<&-
export HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/runtime XAUTHORITY=/tmp/xauth DISPLAY=:321
export GDK_BACKEND=x11 NO_AT_BRIDGE=1 XDG_CACHE_HOME=/tmp/home/.cache
: >"$XAUTHORITY"
xauth -q -f "$XAUTHORITY" add "$DISPLAY" MIT-MAGIC-COOKIE-1 "$(openssl rand -hex 16)"
if command -v Xvfb >/dev/null; then
  Xvfb "$DISPLAY" -screen 0 1280x860x24 -noreset -nolisten tcp -auth "$XAUTHORITY" >/tmp/display.log 2>&1 &
else
  cat >/tmp/dummy.conf <<'XCONF'
Section "Device"
 Identifier "dummy"
 Driver "dummy"
 VideoRam 16384
EndSection
Section "Monitor"
 Identifier "fixture"
 HorizSync 28.0-96.0
 VertRefresh 48.0-75.0
EndSection
Section "Screen"
 Identifier "Private"
 Device "dummy"
 Monitor "fixture"
 DefaultDepth 24
EndSection
Section "ServerFlags"
 Option "AutoAddDevices" "false"
 Option "AutoEnableDevices" "false"
 Option "AllowEmptyInput" "true"
EndSection
XCONF
  export DISPLAY=127.0.0.1:321
  xauth -q -f "$XAUTHORITY" add "$DISPLAY" MIT-MAGIC-COOKIE-1 "$(openssl rand -hex 16)"
  Xorg ":321" -config /tmp/dummy.conf -logfile /tmp/Xorg.log -nolisten unix -nolisten local -listen tcp -noreset -auth "$XAUTHORITY" >/tmp/display.log 2>&1 &
fi
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT
for _ in {1..50}; do
  if xdpyinfo >/dev/null 2>&1; then
    "$DOT_WEBKIT_FIXTURE_PYTHON" -sB -m "$DOT_WEBKIT_FIXTURE" || exit $?
    exit 0
  fi
  kill -0 "$pid" 2>/dev/null || break
  sleep .1
done
tail -18 /tmp/display.log >&2
echo 'Private X11 did not start (Xvfb or Xorg with dummy driver required).' >&2
exit 1
PRIVATE
