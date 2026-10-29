import React from "react";
import { Composition } from "remotion";
import { Edit, Timing } from "./Edit";
import A from "../timings/A.json";
import B from "../timings/B.json";

const FPS = 30;

// Two arms, same Edit component; only the timing file (and with it the voice wav) differs.
export const Root: React.FC = () => (
  <>
    <Composition
      id="ArmA"
      component={Edit}
      width={1080}
      height={1920}
      fps={FPS}
      durationInFrames={Math.ceil((A as Timing).total * FPS)}
      defaultProps={{ timing: A as Timing }}
    />
    <Composition
      id="ArmB"
      component={Edit}
      width={1080}
      height={1920}
      fps={FPS}
      durationInFrames={Math.ceil((B as Timing).total * FPS)}
      defaultProps={{ timing: B as Timing }}
    />
  </>
);
