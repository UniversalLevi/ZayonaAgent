import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

// No rehype-raw: raw HTML in model output is rendered as inert text, never as elements.
export default function Markdown({ text }: { text: string }) {
  return (
    <div className="md break-words">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{ a: ({ href, children }) => <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
