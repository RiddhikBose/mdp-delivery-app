"""PHASE 2 SKELETON - the real robot over ROS 2.  (Not yet tested on hardware.)

Implements the same 4 methods as MockRobot, so the DeliveryManager and the web
app do not change. Run on the Raspberry Pi with ROS 2 sourced:
    ROBOT=ros uvicorn app.main:app --host 0.0.0.0

Interface contract (agree these names with the team before wiring up):
  Hardik  (navigation) : action  /navigate_to_pose   nav2_msgs/action/NavigateToPose
  Sarvesh (safety)     : topic   /safety/status      std_msgs/String  ("clear"|"person"|"obstacle"|"estop")
  Soorya  (ESP32 latch): service /payload/set_latch  std_srvs/SetBool (data=True -> lock)

IMPORTANT: the safety layer must stop the motors by itself (cmd_vel gate /
hardware cutoff). The app only *displays and logs* safety stops; a crash of
this web app must never leave the robot moving.
"""
import asyncio
import math
import threading

import rclpy
from action_msgs.msg import GoalStatus
from nav2_msgs.action import NavigateToPose
from rclpy.action import ActionClient
from rclpy.node import Node
from std_msgs.msg import String
from std_srvs.srv import SetBool

# Waypoint poses in the map frame (x m, y m, yaw rad). Get the real ones from Hardik.
POSES = {
    "HOME": (0.0, 0.0, 0.0),
    "WARD_A": (12.0, 0.0, 0.0),
    "WARD_B": (24.0, 0.0, 0.0),
    "WARD_C": (36.0, 0.0, 0.0),
}


def _to_asyncio(ros_future, loop: asyncio.AbstractEventLoop) -> asyncio.Future:
    """Bridge an rclpy future (spun in another thread) into asyncio."""
    af = loop.create_future()

    def _done(f):
        def _set():
            if af.done():
                return
            exc = f.exception()
            af.set_exception(exc) if exc else af.set_result(f.result())
        loop.call_soon_threadsafe(_set)

    ros_future.add_done_callback(_done)
    return af


class RosRobot:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        rclpy.init()
        self.loop = loop
        self.node = Node("delivery_manager")
        self.nav = ActionClient(self.node, NavigateToPose, "navigate_to_pose")
        self.latch = self.node.create_client(SetBool, "/payload/set_latch")
        self.node.create_subscription(String, "/safety/status", self._on_safety, 10)
        self._safety_cb = None
        self._goal_handle = None
        threading.Thread(target=rclpy.spin, args=(self.node,), daemon=True).start()

    def set_safety_callback(self, cb) -> None:
        self._safety_cb = cb

    def _on_safety(self, msg: String) -> None:
        if self._safety_cb:
            self.loop.call_soon_threadsafe(self._safety_cb, msg.data)

    async def navigate_to(self, waypoint: str, on_feedback) -> bool:
        ok = await self.loop.run_in_executor(None, lambda: self.nav.wait_for_server(timeout_sec=5.0))
        if not ok:
            return False
        x, y, yaw = POSES[waypoint]
        goal = NavigateToPose.Goal()
        goal.pose.header.frame_id = "map"
        goal.pose.pose.position.x = x
        goal.pose.pose.position.y = y
        goal.pose.pose.orientation.z = math.sin(yaw / 2)
        goal.pose.pose.orientation.w = math.cos(yaw / 2)

        total = None

        def _fb(msg):
            nonlocal total
            rem = float(msg.feedback.distance_remaining)
            total = total or max(rem, 0.01)
            self.loop.call_soon_threadsafe(on_feedback, waypoint, rem, total)

        gh = await _to_asyncio(self.nav.send_goal_async(goal, feedback_callback=_fb), self.loop)
        if not gh.accepted:
            return False
        self._goal_handle = gh
        try:
            result = await _to_asyncio(gh.get_result_async(), self.loop)
            return result.status == GoalStatus.STATUS_SUCCEEDED
        except asyncio.CancelledError:
            gh.cancel_goal_async()  # staff pressed Cancel: stop the nav goal
            raise
        finally:
            self._goal_handle = None

    async def cancel(self) -> None:
        if self._goal_handle is not None:
            await _to_asyncio(self._goal_handle.cancel_goal_async(), self.loop)

    async def set_latch(self, locked: bool) -> bool:
        ok = await self.loop.run_in_executor(None, lambda: self.latch.wait_for_service(timeout_sec=3.0))
        if not ok:
            return False
        res = await _to_asyncio(self.latch.call_async(SetBool.Request(data=locked)), self.loop)
        return bool(res.success)
