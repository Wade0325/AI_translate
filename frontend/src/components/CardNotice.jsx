/** @param {{ testId: string, paddingLeft?: number, style?: import('react').CSSProperties, children: import('react').ReactNode }} props */
export function CardNotice({ testId, paddingLeft = 56, style, children }) {
    return (
        <div
            data-testid={testId}
            style={{
                borderTop: "1px solid rgba(212, 167, 45, 0.2)",
                background: "rgba(212, 167, 45, 0.06)",
                padding: `8px 12px 10px ${paddingLeft}px`,
                ...style,
            }}
        >
            {children}
        </div>
    )
}
