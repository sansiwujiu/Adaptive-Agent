import base64
import json
import subprocess
import time
import re
from utils import ui_tars_utils, showui_utils, os_atlas_utils, qwen_utils, mai_ui_utils
import infer
import requests
from concurrent.futures import ThreadPoolExecutor
from config import load_config
from .naming import DEFAULT_EXECUTOR, normalize_executor_name
from prompt import PLANNING_PROMPT, ACTION_PROMPT_UITARS, DESCRIPTION_PROMPT, REPLANNING_PROMPT, ACTION_PROMPT_SHOWUI, ACTION_PROMPT_QWEN3, ACTION_PROMPT_OS_ATLAS,ACTION_PROMPT_MAIUI



def capture_and_encode(device_image_path="/data/local/tmp/screen.png", local_image_path="screen.png"):
    # 1. Take screenshot using adb
    # Use screencap to capture a screenshot on Android, then pull it to local
    subprocess.run(f"adb shell screencap -p {device_image_path}", shell=True, check=True)

    # 2. Pull screenshot from device to local
    subprocess.run(f"adb pull {device_image_path} {local_image_path}", shell=True, check=True)

    # 3. Delete temporary file on device
    subprocess.run(f"adb shell rm {device_image_path}", shell=True, check=True)

    # 4. Convert image to base64 Data URL
    with open(local_image_path, "rb") as f:
        encoded_bytes = base64.b64encode(f.read())
        encoded_str = encoded_bytes.decode("utf-8")
        data_url = f"data:image/png;base64,{encoded_str}"

    return data_url



class DeviceAgent:
    def __init__(
            self,
            llm: infer.Gpt4Wrapper | None,
            slm: infer.SLMWrapper,
            name=DEFAULT_EXECUTOR,
            wait_after_action_seconds: float = 2.0,
            config_loader = None,
        ):
        """Initialize an Adaptive-Agent device agent.
        
        Args:
            env: The environment.
            llm: The multimodal LLM wrapper used by legacy mode.
            slm: The small language model wrapper.
            name: The name of the agent.
            wait_after_action_seconds: The number of seconds to wait after an action
            config_loader: Configuration loader instance.
        """
        if config_loader is None:
            config_loader = load_config()
        
        self.llm = llm
        self.slm = slm
        self.name = normalize_executor_name(name)
        self.history = []
        self.additional_guidelines = None
        self.wait_after_action_seconds = wait_after_action_seconds
        self.vision_config = config_loader.get_vision_config()
    # 📌 Provide utility methods to avoid code duplication
    def _needs_ui_tars(self, step_str: str) -> bool:
        # If step is text input, delete or press, no need UI-TARS
        if step_str.startswith(("INPUT", "DELETE TEXT", "PRESS_BACK", "PRESS_HOME")):
            return False
        return True

    def _needs_executor(self, step_str: str) -> bool:
        if step_str.startswith(("INPUT", "DELETE TEXT", "PRESS_BACK", "PRESS_HOME", "ENTER")):
            return False
        return True

    def _get_action_prompt(self, step_str: str) -> str:
        if self.name == 'ui-tars':
            return ACTION_PROMPT_UITARS.format(goal=step_str)
        if self.name == 'showui':
            return ACTION_PROMPT_SHOWUI.format(goal=step_str)
        if self.name == 'qwen3':
            return ACTION_PROMPT_QWEN3.format(goal=step_str)
        if self.name == 'os-atlas':
            return ACTION_PROMPT_OS_ATLAS.format(goal=step_str)
        if self.name == 'mai-ui':
            return ACTION_PROMPT_MAIUI.format(goal=step_str)
        raise ValueError(f"Unsupported executor agent: {self.name}")

    def _run_action_output(self, action_output: str):
        if self.name == 'ui-tars':
            return ui_tars_utils.run_from_response(action_output)
        if self.name == 'showui':
            return showui_utils.run_from_response(action_output)
        if self.name == 'qwen3':
            return qwen_utils.run_from_response(action_output)
        if self.name == 'os-atlas':
            return os_atlas_utils.run_from_response(action_output)
        if self.name == 'mai-ui':
            return mai_ui_utils.run_from_response(action_output)
        raise ValueError(f"Unsupported executor agent: {self.name}")

    def _execute_action(self, step_str, image):
        match_1 = re.match(r'INPUT \[(.*)\]', step_str)
        if step_str.startswith('DELETE TEXT'):
            # send DEL key multiple times to clear text (use KEYCODE_DEL = 67)
            cmd = ["adb", "shell", "input", "keyevent", "67"]
            for _ in range(10):
                subprocess.run(cmd, check=True)
        elif match_1:
            input_text = match_1.group(1)
            # adb input text requires spaces encoded as %s or properly escaped adb shell am broadcast -a ADB_INPUT_TEXT --es msg 'mobile simulation test'            
            safe_text = input_text.replace(" ", "%s")
            cmd = ["adb", "shell", "input", "text", safe_text]  # 更换命令格式
            subprocess.run(cmd, check=True)
        elif step_str == 'PRESS_BACK':
            subprocess.run(["adb", "shell", "input", "keyevent", "KEYCODE_BACK"], check=True)
        elif step_str == 'PRESS_HOME':
            subprocess.run(["adb", "shell", "input", "keyevent", "KEYCODE_HOME"], check=True)
        elif step_str == 'ENTER':
            subprocess.run(["adb", "shell", "input", "keyevent", "KEYCODE_ENTER"], check=True)
        else:
            if self.name == 'ui-tars':
                action_output, is_safe, raw_response = self.slm.predict_mm(
                    ACTION_PROMPT_UITARS.format(goal=step_str),
                    image,
                )
                print("\n========== RAW UI-TARS OUTPUT ==========")
                print(action_output)
                print("========================================\n")
                ui_tars_utils.run_from_response(action_output)
            elif self.name == 'showui':
                action_output, is_safe, raw_response = self.slm.predict_mm(
                    ACTION_PROMPT_SHOWUI.format(goal=step_str),
                    image,
                )
                showui_utils.run_from_response(action_output)
            elif self.name == 'qwen3':
                action_output, is_safe, raw_response = self.slm.predict_mm(
                    ACTION_PROMPT_QWEN3.format(goal=step_str),
                    image,
                )
                qwen_utils.run_from_response(action_output)
            elif self.name == 'os-atlas':
                action_output, is_safe, raw_response = self.slm.predict_mm(
                    ACTION_PROMPT_OS_ATLAS.format(goal=step_str),
                    image,
                )
                os_atlas_utils.run_from_response(action_output)
            elif self.name == 'mai-ui':
                action_output, is_safe, raw_response = self.slm.predict_mm(
                    ACTION_PROMPT_MAIUI.format(goal=step_str),
                    image,
                )
                print(f"\n========== RAW {self.name} OUTPUT ==========")
                print(action_output)
                print("========================================\n")
                self._run_action_output(action_output)




    def _infer_description(self, image):
        try:
            return self._infer_observer_text(
                DESCRIPTION_PROMPT,
                [image],
                purpose='description',
            )
        except Exception as e:
            return f"Observer request error: {e}"

    def _infer_summary(self, before_image, after_image, expectation, step="current step"):
        try:
            result = self._infer_transition_observation(
                before_image,
                after_image,
                step,
                expectation,
            )
        except Exception as e:
            return f"The expectation was not met because the observer request failed: {e}"
        evidence = "; ".join(str(item) for item in result.get("evidence", [])) or "none"
        if (
            str(result.get("action_result", "")).upper() == "SUCCESS"
            and str(result.get("step_progress", "")).upper() == "STEP_COMPLETED"
        ):
            return f"Expectation met. Evidence: {evidence}"
        reason = result.get("uncertainty_reason") or "required completion evidence is missing"
        return f"The expectation was not met. Reason: {reason}. Evidence: {evidence}"

    @staticmethod
    def _extract_observer_json(text):
        fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.I | re.S)
        candidate = fenced.group(1) if fenced else text[text.find("{"): text.rfind("}") + 1]
        if not candidate:
            raise ValueError("Observer response did not contain a JSON object")
        # Some OpenAI-compatible observer servers occasionally emit literal
        # newlines or tabs inside JSON strings.  They are invalid under strict
        # JSON but recoverable without changing the structured meaning.
        value = json.loads(candidate, strict=False)
        if not isinstance(value, dict):
            raise ValueError("Observer response JSON must be an object")
        return value

    def _validate_observer_preconditions(self, image, preconditions, ui_semantics=None):
        prompt = f"""
Decide whether ALL action preconditions are currently satisfied by this mobile screenshot.
Preconditions: {json.dumps(preconditions, ensure_ascii=False)}
Previous UI semantics (context only): {ui_semantics or 'unknown'}
Return exactly one valid JSON object and nothing else:
{{"met": true, "confidence": 0.0, "evidence": ["visible evidence"]}}
Do not use Markdown fences, XML tags, analysis, comments, trailing commas, or unescaped
line breaks inside strings. Use double quotes for every key and string value.
If evidence is missing or uncertain, return met=false.
""".strip()
        content = self._infer_observer_text(prompt, [image], purpose='summary')
        try:
            return self._extract_observer_json(content)
        except (json.JSONDecodeError, ValueError):
            retry_prompt = f"""
Your previous response was not valid JSON. Re-evaluate the same screenshot and decide
whether ALL of these action preconditions are satisfied:
{json.dumps(preconditions, ensure_ascii=False)}
Return exactly this JSON shape and no other text:
{{"met": false, "confidence": 0.0, "evidence": ["visible evidence"]}}
The response must be parseable by json.loads. Use double quotes, no Markdown, no
comments, no trailing commas, and no literal newlines inside strings.
If evidence is missing or uncertain, keep met=false.
""".strip()
            retry_content = self._infer_observer_text(
                retry_prompt,
                [image],
                purpose='summary',
            )
            return self._extract_observer_json(retry_content)

    def _infer_transition_observation(
        self,
        before_image,
        after_image,
        step,
        expectation,
        task_goal=None,
        remaining_steps=None,
    ):
        remaining_steps = list(remaining_steps or [])
        prompt = f"""
Compare the before and after mobile screenshots for this semantic step:
{step}
Expected completion evidence: {expectation}
Complete user goal: {task_goal or 'not provided'}
Remaining planned steps after this step: {json.dumps(remaining_steps, ensure_ascii=False)}

Judge step completion and whole-task completion separately:
- STEP_COMPLETED means only that the current semantic step's expectation is met.
- TASK_COMPLETED means the after screenshot contains direct visible evidence that
  the COMPLETE USER GOAL is finished, not merely that the current step succeeded.
- Remaining planned steps are advisory because an earlier action can make later
  steps redundant. If the after screenshot already contains direct evidence that
  the complete user goal is finished, return TASK_COMPLETED even when planned
  steps remain. Otherwise return TASK_IN_PROGRESS when necessary steps remain.
- Never infer TASK_COMPLETED solely from action success or general UI change.
- Match the exact expected state, not merely related text. If the expectation says
  a named page is opened, seeing that name only as a selectable row, tile, search
  result, or navigation option on a different page is NOT STEP_COMPLETED.
- Distinguish opening an editor from setting its value. Opening a text field,
  date picker, or time picker is IN_PROGRESS unless that open editor is itself
  the expectation. If the expectation names exact text, a date, a clock time,
  a duration, or an on/off state, STEP_COMPLETED requires that exact value to be
  visibly present in the after screenshot.
- A chooser, menu, or buttons offering "Task", "Event", "Create", or a similar
  destination is only an intermediate surface. Do not call it the destination
  form/screen until the form or screen content is actually visible.
- The after_ui_summary and evidence must directly support the expectation. For
  example, "Bluetooth is visible on Connection preferences" does not prove that
  the Bluetooth settings page is open; return IN_PROGRESS in that case.
- For a notification shade or Quick Settings step, require visible overlay
  content such as Quick Settings tiles, notification cards, or the brightness
  slider. A home screen, status bar, thin bar, or the swipe gesture alone does
  not prove that the shade opened; return IN_PROGRESS.

OUTPUT CONTRACT:
- Return exactly one valid JSON object and nothing else.
- The first output character must be {{ and the last output character must be }}.
- Do not use Markdown fences, XML tags, analysis, explanations, or text before/after the JSON.
- Include every key shown below. Do not rename keys and do not add keys.
- Use only the listed uppercase enum values.

Required JSON shape:
{{
  "before_ui_summary": "brief visible state before the action",
  "after_ui_summary": "brief visible state after the action",
  "action_result": "SUCCESS|FAILED|UNCERTAIN|EXECUTION_ERROR",
  "ui_changed": true,
  "step_progress": "IN_PROGRESS|STEP_COMPLETED|STEP_BLOCKED|STEP_UNKNOWN",
  "task_progress": "TASK_IN_PROGRESS|TASK_COMPLETED|TASK_UNKNOWN",
  "evidence": ["visible title, text, or control state"],
  "confidence": 0.0,
  "uncertainty_reason": null
}}

Set ui_changed to a JSON boolean, confidence to a JSON number from 0.0 to 1.0,
evidence to a JSON array of strings, and uncertainty_reason to null when there
is no uncertainty. Do not treat any UI change by itself as success.
""".strip()
        content = self._infer_observer_text(
            prompt,
            [before_image, after_image],
            purpose='summary',
        )
        return self._extract_observer_json(content)

    def _infer_observer_text(self, prompt, images, purpose='summary'):
        """Call the observer transport shared by both runtimes."""
        vision_config = self.vision_config
        if purpose == 'description':
            url = vision_config.get('description_api_url')
            model_name = vision_config.get('description_model_name')
        elif purpose == 'summary':
            url = vision_config.get('summary_api_url')
            model_name = vision_config.get('summary_model_name')
        else:
            raise ValueError(f"Unsupported observer purpose: {purpose}")

        content = [{"type": "text", "text": prompt}]
        content.extend(
            {"type": "image_url", "image_url": {"url": image}}
            for image in images
        )
        payload = {
            "model": model_name,
            "messages": [
                {
                    "role": "user",
                    "content": content,
                }
            ],
            "max_tokens": vision_config.get('max_tokens', 256),
            "temperature": vision_config.get('temperature', 0),
        }
        response = requests.post(url, json=payload, timeout=120)
        if not response.ok:
            detail = response.text.strip()
            if len(detail) > 2000:
                detail = detail[:2000] + "..."
            raise RuntimeError(
                f"Observer HTTP {response.status_code}: {detail or response.reason}"
            )
        return infer.extract_response_content(response.json())

    def _infer_next_action(self, image, goal_step):
        action_output, is_safe, raw_response = self.slm.predict_mm(
            self._get_action_prompt(goal_step),
            image,
        )
        print(f"\n========== RAW {self.name} NEXT ACTION ==========")
        print(action_output)
        print("============================================\n")
        return action_output


    def step(self, goal: str, step_n: int, steps: list, expectations: list, descriptions: list, total_tokens: int, llm_calls: int) -> tuple:
        print(f"----------step {step_n + 1}")

        # ============ Step 1: Screenshot + Planning + Execution ============
        if step_n == 0:
            # Capture image + Planning
            image = capture_and_encode()
            planning_prompt = PLANNING_PROMPT.format(instruction=goal)
            planning_output, is_safe, raw_response, tokens = self.llm.predict_mm(
                planning_prompt,
                image,
            )
            total_tokens += tokens
            llm_calls += 1
            print(planning_output)

            # ✅ Consistent with original logic: Parse JSON plan
            json_start = planning_output.find('```json')
            if json_start == -1:
                json_start = planning_output.find('```')
            json_end = planning_output.find('```', json_start + 3) if json_start != -1 else -1
            if json_start == -1 or json_end == -1:
                print("No JSON plan found in response")
                return steps, expectations, descriptions, total_tokens, llm_calls, None

            json_content = planning_output[json_start + 3:json_end].strip().lstrip('JSON')
            json_content = json_content.replace('\n', '').replace('\r', '').replace('\t', '').strip()
            try:
                plan_dict = json.loads(json_content)
            except json.JSONDecodeError as e:
                print(f"Failed to parse JSON plan: {e}")
                return steps, expectations, descriptions, total_tokens, llm_calls, None

            plan_steps = plan_dict.get('Plan') if isinstance(plan_dict.get('Plan'), dict) else plan_dict
            steps = [v.get('step') for v in plan_steps.values() if isinstance(v, dict) and v.get('step')]
            expectations = [v.get('expectation') for v in plan_steps.values() if isinstance(v, dict) and v.get('expectation')]

            if not steps:
                print("No executable steps found in plan")
                return steps, expectations, descriptions, total_tokens, llm_calls, None

            # ✅ Execute step 0 action
            print(f'Executing step: {steps[0]}')
            self._execute_action(steps[0], image)

            # Wait after execution & capture again: Enter concurrent logic
            time.sleep(self.wait_after_action_seconds)
            after_image = capture_and_encode()
            before_image = image

        else:
            # ✅ after_image passed from previous round
            before_image = self.before_image
            after_image = self.after_image

        # ============ Image ready → Concurrent summary + description + next step prediction ============

        curr_expectation = expectations[step_n]
        next_step = steps[step_n + 1] if step_n + 1 < len(steps) else None

        with ThreadPoolExecutor() as executor:
            # If next step exists, predict UI-TARS action in parallel
            future_action = None
            if next_step and self._needs_executor(next_step):
                future_action = executor.submit(self._infer_next_action, after_image, next_step)

            # Run observer calls serially to avoid vLLM multimodal cache races.
            summary_output = self._infer_summary(
                before_image,
                after_image,
                curr_expectation,
                steps[step_n],
            )
            is_success = not bool(re.search(r'\bnot\b', summary_output.lower()))

            # Description output
            description_output = self._infer_description(after_image)
            print("Description:\n", description_output)
            descriptions.append(description_output)
            print("Summary:\n", summary_output)

        # ============ Success / Failure judgment ============
        if is_success:
            print("Summary success.")

            # If next step exists: execute
            if next_step:
                if future_action:
                    action_output = future_action.result()
                    print("Action:\n", action_output)
                    self._run_action_output(action_output)
                else:
                    print(f'Executing step: {next_step}')
                    self._execute_action(next_step, after_image)

                # Run action → take new screenshot → for next round
                time.sleep(self.wait_after_action_seconds)
                self.before_image = after_image
                self.after_image = capture_and_encode()
            else:
                print("No further steps. Goal completed.")
                return steps, expectations, descriptions, total_tokens, llm_calls, True

            # Return to continue next loop
            return steps, expectations, descriptions, total_tokens, llm_calls, False

        else:
            # ❌ Current step failed to meet expectation → failure → no action execution → enter Replan
            print("Summary failed. Replan needed.")

            replanning_prompt = REPLANNING_PROMPT.format(
                goal=goal,
                original_plan=json.dumps({"steps": steps, "expectations": expectations}),
                descriptions=descriptions,
                summary=summary_output,
                description=description_output,
            )
            replanning_output, is_safe, raw_response, tokens = self.llm.predict_mm(
                replanning_prompt,
                after_image
            )
            total_tokens += tokens
            llm_calls += 1
            print('Replanning output:\n', replanning_output)
            if replanning_output == "No need to replan." and step_n == len(steps) - 1:
                return steps, expectations, descriptions, total_tokens, llm_calls, True
                        # If next step exists: execute
            if replanning_output == "No need to replan.":
                if next_step:
                    if future_action:
                        action_output = future_action.result()
                        print("Action:\n", action_output)
                        self._run_action_output(action_output)
                    else:
                        print(f'Executing step: {next_step}')
                        self._execute_action(next_step, after_image)

                    # Run action → take new screenshot → for next round
                    time.sleep(self.wait_after_action_seconds)
                    self.before_image = after_image
                    self.after_image = capture_and_encode()
                else:
                    print("No further steps. Goal completed.")
                    return steps, expectations, descriptions, total_tokens, llm_calls, True

                # Return to continue next loop
                return steps, expectations, descriptions, total_tokens, llm_calls, False

            # ✅ Keep original replanning JSON parsing logic
            json_start = replanning_output.find('```json')
            if json_start == -1:
                json_start = replanning_output.find('```')
            json_end = replanning_output.find('```', json_start + 3) if json_start != -1 else -1
            if json_start == -1 or json_end == -1:
                print("No JSON plan found in response")
                return steps, expectations, descriptions, total_tokens, llm_calls, False

            json_content = replanning_output[json_start + 3:json_end].strip().lstrip('JSON')
            json_content = json_content.replace('\n', '').replace('\r', '').replace('\t', '').strip()
            try:
                plan_dict = json.loads(json_content)
            except json.JSONDecodeError as e:
                print(f"Failed to parse JSON plan: {e}")
                return steps, expectations, descriptions, total_tokens, llm_calls, False

            # Update steps, expectations
            steps = steps[:step_n + 1] + [v.get('step') for v in plan_dict.values() if isinstance(v, dict) and v.get('step')]
            expectations = expectations[:step_n + 1] + [v.get('expectation') for v in plan_dict.values() if isinstance(v, dict) and v.get('expectation')]

            new_step = steps[step_n + 1]   # After replanning, steps[:step_n+1] are preserved, next step is the first step of new plan
            print(f"Executing replanned step: {new_step}")
            self._execute_action(new_step, after_image)

            # Take screenshot and enter next round
            time.sleep(self.wait_after_action_seconds)
            self.before_image = after_image
            self.after_image = capture_and_encode()
            return steps, expectations, descriptions, total_tokens, llm_calls, False
