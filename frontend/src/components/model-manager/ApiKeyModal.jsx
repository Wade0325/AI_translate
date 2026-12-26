import { Modal, Input } from 'antd';

export default function ApiKeyModal({
    open,
    providerLabel,
    apiKey,
    onApiKeyChange,
    onOk,
    onCancel,
}) {
    return (
        <Modal
            title={`編輯API - ${providerLabel}`}
            open={open}
            onOk={onOk}
            onCancel={onCancel}
            okText="保存"
            cancelText="關閉"
            width={800}
            destroyOnHidden
        >
            <div style={{ marginBottom: '24px' }}>
                <div style={{ marginBottom: '8px', fontWeight: 500 }}>API金鑰</div>
                <Input
                    placeholder="API Key"
                    value={apiKey}
                    onChange={(e) => onApiKeyChange(e.target.value)}
                />
            </div>
        </Modal>
    );
}
