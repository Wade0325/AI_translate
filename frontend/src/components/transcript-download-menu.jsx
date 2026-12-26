import { Dropdown, message } from "antd"
import { api } from "@/services/api"
import { downloadBlob } from "@/utils/download"
import { ORIGINAL, downloadMenuItems, downloadTarget, transcriptFileName } from "@/utils/transcriptVersions"

/**
 * @param {{
 *   taskUuid: string,
 *   fileName: string | null | undefined,
 *   withOriginal: boolean,
 *   trigger?: ("hover" | "click")[],
 *   children: import("react").ReactNode,
 * }} props
 */
export function TranscriptDownloadMenu({ taskUuid, fileName, withOriginal, trigger, children }) {
    const onClick = async ({ key }) => {
        const { version, format } = downloadTarget(key)
        try {
            const content = await api.history.downloadTranscript(taskUuid, format, { version })
            downloadBlob(content, transcriptFileName(fileName || "transcript", format, version))
            const label = format.toUpperCase()
            message.success(version === ORIGINAL ? `已下載原始轉錄的 ${label} 檔` : `已下載 ${label} 檔`)
        } catch (error) {
            console.error("下載轉錄結果失敗:", error)
            message.error(error?.message || "下載失敗")
        }
    }

    const items = /** @type {import("antd").MenuProps["items"]} */ (/** @type {unknown} */ (downloadMenuItems(withOriginal)))
    return (
        <Dropdown trigger={trigger} menu={{ items, onClick }}>
            {children}
        </Dropdown>
    )
}
