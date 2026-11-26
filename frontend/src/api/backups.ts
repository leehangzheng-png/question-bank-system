import apiClient, { type ApiResponse } from './client'

export type BackupFormat = 'package_v1' | 'legacy_sql_gzip'
export type BackupVerificationState = 'verified' | 'checksum_recorded' | 'unverified' | 'missing' | 'corrupt'

export interface BackupItem {
  id: number
  filename: string
  size_kb: number
  note: string | null
  created_at: string
  backup_format: BackupFormat
  includes_assets: boolean
  sha256: string | null
  verification_state: BackupVerificationState
}

export interface RestoreValidationReport {
  integrity: string
  foreign_key_violations: number
  revision: string
  table_count: number
  asset_count: number
}

export interface RestoreResult {
  backup_id: number
  operation_id: string
  source_sha256: string
  snapshot_id: string
  validation: RestoreValidationReport
  backup_format: BackupFormat
  restored_asset_count: number
  reused_asset_count: number
  rolled_back: boolean
  message: string
}

export function getBackups() {
  return apiClient.get<ApiResponse<BackupItem[]>>('/backups/')
}

export function createBackup(note?: string) {
  return apiClient.post<ApiResponse<BackupItem>>('/backups/', { note })
}

export function restoreBackup(id: number) {
  return apiClient.post<ApiResponse<RestoreResult>>(`/backups/${id}/restore`)
}

export function verifyBackup(id: number) {
  return apiClient.post<ApiResponse<BackupItem>>(`/backups/${id}/verify`)
}

export function deleteBackup(id: number) {
  return apiClient.delete<ApiResponse<null>>(`/backups/${id}`)
}
