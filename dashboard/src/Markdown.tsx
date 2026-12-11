import { useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";

function CodeBlock({ children, ...props }: React.HTMLAttributes<HTMLElement> & { children?: React.ReactNode }) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    const text = String(children ?? "").replace(/\n$/, "");
    navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }).catch(() => {});
  };
  return (
    <div className="group relative">
      <button onClick={copy} className="copy-btn" title="Copy code" aria-label="Copy code">
        {copied ? "Copied" : "Copy"}
      </button>
      <pre>
        <code {...props}>{children}</code>
      </pre>
    </div>
  );
}

// No rehype-raw: raw HTML in model output is rendered as inert text, never as elements.
export default function Markdown({ text }: { text: string }) {
  return (
    <div className="md break-words">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeHighlight]}
        components={{
          a: ({ href, children }) => <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>,
          pre: ({ children }) => {
            // children is a single <code> element produced by rehype-highlight; unwrap it into CodeBlock.
            const child = Array.isArray(children) ? children[0] : children;
            const codeProps = (child as { props?: React.HTMLAttributes<HTMLElement> } | undefined)?.props;
            return <CodeBlock {...codeProps}>{codeProps?.children}</CodeBlock>;
          },
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
