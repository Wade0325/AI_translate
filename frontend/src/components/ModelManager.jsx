import { useState, createContext, useContext, useCallback, useEffect } from 'react';
import { message } from 'antd';
import { useProviderList } from '../hooks/useProviderList';
import { missingApiKey, modelForProvider, providerLabel, providerTestRequest } from '../utils/providerList';
import { api, ApiError } from '../services/api';
import ApiKeyModal from './model-manager/ApiKeyModal';
import PromptModal from './model-manager/PromptModal';

const ModelManagerContext = createContext(null);

// 舊版把含明文金鑰的設定快取在 localStorage（providerConfig_<provider>），載入時清掉
const LEGACY_CONFIG_PREFIX = 'providerConfig_';

function purgeLegacyStoredConfigs() {
    try {
        Object.keys(localStorage)
            .filter((key) => key.startsWith(LEGACY_CONFIG_PREFIX))
            .forEach((key) => localStorage.removeItem(key));
    } catch (e) {
        console.error('清除舊版 localStorage 設定失敗:', e);
    }
}

/** 清空代表刪掉金鑰；沒帶（undefined，轉錄頁「編輯參數」只存提示詞範本）就照舊送回存的金鑰。 */
function apiKeysToSave(field, storedKeys) {
    if (field === undefined) return storedKeys || [''];
    return field.trim() ? [field] : [];
}

export const useModelManager = () => {
    const context = useContext(ModelManagerContext);
    if (!context) {
        throw new Error('useModelManager must be used within a ModelManagerProvider');
    }
    return context;
};

const ModelManagerProvider = ({ children }) => {
    const [isModalOpen, setIsModalOpen] = useState(false);
    const [editingProvider, setEditingProvider] = useState('');
    const [apiKey, setApiKey] = useState('');
    const [providerConfigs, setProviderConfigs] = useState({});

    const [isParamsModalOpen, setIsParamsModalOpen] = useState(false);
    const [editingParamsProvider, setEditingParamsProvider] = useState('');
    const [promptText, setPromptText] = useState('');

    const { providerList } = useProviderList();
    const labelOf = useCallback((provider) => providerLabel(providerList, provider), [providerList]);
    const modelToStore = useCallback(
        (provider, storedModel) => modelForProvider(providerList, provider, storedModel) ?? storedModel ?? '',
        [providerList],
    );

    useEffect(() => {
        purgeLegacyStoredConfigs();
    }, []);

    const getProviderConfig = useCallback(async (provider) => {
        if (providerConfigs[provider]) {
            return providerConfigs[provider];
        }

        try {
            const data = await api.settings.getProvider(provider);
            if (data) {
                setProviderConfigs(prev => ({ ...prev, [provider]: data }));
                return data;
            }
            return null;
        } catch (error) {
            console.error(`從後端獲取 ${provider} 設定時發生網路錯誤:`, error);
            message.error(`獲取 ${labelOf(provider)} 設定失敗`);
            return null;
        }
    }, [providerConfigs, labelOf]);

    const saveProviderConfig = useCallback(async (provider, partialConfig) => {
        message.loading({ content: `正在保存 ${labelOf(provider)} 的設定...`, key: 'saveConfig' });

        const latestConfig = await getProviderConfig(provider) || {};

        const { apiKey: keyField, ...rest } = partialConfig;
        const payload = {
            ...latestConfig,
            ...rest,
            provider: provider,
            apiKeys: apiKeysToSave(keyField, latestConfig.apiKeys),
            model: modelToStore(provider, latestConfig.model),
        };

        try {
            await api.settings.saveProvider(payload);
        } catch (error) {
            const detail = error instanceof ApiError
                ? `後端保存失敗: ${error.message}`
                : `保存時發生網路錯誤: ${error.message}`;
            message.error({ content: detail, key: 'saveConfig' });
            return false;
        }

        let savedConfig = null;
        try {
            savedConfig = await api.settings.getProvider(provider);
        } catch (e) {
            console.error(`重新讀取 ${provider} 設定失敗:`, e);
        }
        setProviderConfigs(prev => {
            const next = { ...prev };
            if (savedConfig) {
                next[provider] = savedConfig;
            } else {
                delete next[provider];
            }
            return next;
        });
        message.success({ content: '設定保存成功！', key: 'saveConfig' });
        return savedConfig || true;
    }, [getProviderConfig, modelToStore, labelOf]);

    const handleEditProvider = useCallback(async (provider) => {
        setEditingProvider(provider);
        const config = await getProviderConfig(provider);

        setApiKey(config?.apiKeys?.[0] ?? '');

        setIsModalOpen(true);
    }, [getProviderConfig]);

    const handleOk = async () => {
        const success = await saveProviderConfig(editingProvider, { apiKey });
        if (success) {
            setIsModalOpen(false);
        }
    };

    const handleCancel = () => {
        setIsModalOpen(false);
    };

    const handleEditProviderParams = useCallback(async (provider) => {
        setEditingParamsProvider(provider);
        const config = await getProviderConfig(provider);
        if (config?.prompt) {
            setPromptText(config.prompt);
        } else {
            try {
                const data = await api.settings.defaultPrompt();
                setPromptText(data?.template || '');
            } catch {
                setPromptText('');
            }
        }
        setIsParamsModalOpen(true);
    }, [getProviderConfig]);

    const handleParamsOk = async () => {
        const success = await saveProviderConfig(editingParamsProvider, {
            prompt: promptText,
        });
        if (success) {
            setIsParamsModalOpen(false);
        }
    };

    const handleParamsCancel = () => {
        setIsParamsModalOpen(false);
    };

    const handleTestProvider = useCallback(async (provider, model, device = null) => {
        message.loading({ content: `正在測試 ${labelOf(provider)}...`, key: 'testInterface' });

        const config = await getProviderConfig(provider);
        if (missingApiKey(providerList, provider, config)) {
            message.error({ content: '沒有可用的 API 金鑰來進行測試。', key: 'testInterface' });
            return;
        }

        try {
            const result = await api.settings.testProvider(
                providerTestRequest(providerList, provider, config, model, device));
            if (result.success) {
                message.success({ content: result.message, key: 'testInterface', duration: 5 });
            } else {
                message.error({ content: result.message, key: 'testInterface', duration: 5 });
            }
        } catch (error) {
            console.error(`測試 ${provider} 時發生錯誤:`, error);
            const errMsg = error instanceof ApiError
                ? (error.payload?.message || error.message)
                : (error.message || '網絡問題');
            message.error({
                content: `${labelOf(provider)} 測試失敗：${errMsg}`,
                key: 'testInterface',
                duration: 6,
            });
        }
    }, [getProviderConfig, labelOf, providerList]);

    const contextValue = {
        handleEditProvider,
        handleEditProviderParams,
        handleTestProvider,
        getProviderConfig,
        saveProviderConfig,
    };

    return (
        <ModelManagerContext.Provider value={contextValue}>
            {children}

            <ApiKeyModal
                open={isModalOpen}
                providerLabel={labelOf(editingProvider)}
                apiKey={apiKey}
                onApiKeyChange={setApiKey}
                onOk={handleOk}
                onCancel={handleCancel}
            />

            <PromptModal
                open={isParamsModalOpen}
                providerLabel={labelOf(editingParamsProvider)}
                value={promptText}
                onChange={setPromptText}
                onOk={handleParamsOk}
                onCancel={handleParamsCancel}
            />
        </ModelManagerContext.Provider>
    );
};

export default ModelManagerProvider;
