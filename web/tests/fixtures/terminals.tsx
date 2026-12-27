import { RefreshRuntimeContext } from "../../src/core/useResource";
import { resourceKeyId } from "../../src/core/resourceStore";
import { terminalsProfile } from "../../src/terminals/terminalResources";
import { runtime } from "./resourceRuntime";
import { useState } from "react";
import { createRoot } from "react-dom/client";
import { TerminalButton } from "../../src/terminals/TerminalButton";
import { Terminals } from "../../src/terminals/Terminals";
import { useTheme } from "../../src/ui/useTheme";
import "../../src/styles.css";

function Fixture() {
  const [visible, setVisible] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const { setTheme, setMode } = useTheme();
  return (
    <main style={{ padding: 24, position: "relative", height: "100vh" }}>
      <nav>
        <button onClick={() => setVisible(false)}>Research</button>
        <TerminalButton projectId="alpha" open={visible} onClick={() => setVisible(true)} />
        <button
          onClick={() => {
            setRefresh((value) => value + 1);
            runtime.store.invalidate(resourceKeyId(terminalsProfile("alpha").key));
          }}
        >
          Refresh project
        </button>
        <button onClick={() => setTheme("aqua")}>Aqua</button>
        <button onClick={() => setTheme("classic")}>Classic</button>
        <button onClick={() => setMode("system")}>System</button>
        <button onClick={() => setMode("light")}>Light</button>
        <button onClick={() => setMode("dark")}>Dark</button>
      </nav>
      <h2>Research</h2>
      {visible && (
        <Terminals
          projectId="alpha"
          chatId="chat"
          codeBase="/api/projects/alpha/chats/chat/code"
          revision={String(refresh)}
          layout={{ top: 90, width: Math.min(720, window.innerWidth), handle: null }}
          beside={false}
          onClose={() => setVisible(false)}
        />
      )}
    </main>
  );
}
createRoot(document.getElementById("root")!).render(
  <RefreshRuntimeContext.Provider value={runtime}>
    <Fixture />
  </RefreshRuntimeContext.Provider>,
);
