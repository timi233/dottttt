"""Synthetic control flow only; no real Xcode, device, browser, or HTTP call."""
import json
import os
from subprocess import CompletedProcess, TimeoutExpired
from unittest import TestCase, mock

from . import ios_disposable_http_lifecycle as m

SHA = "a" * 40
OLD = "10000000-0000-4000-9000-000000000000"
NEW = "20000000-0000-4000-9000-000000000000"
RT = "com.apple.CoreSimulator.SimRuntime.iOS-26-4"
KIND = "com.apple.CoreSimulator.SimDeviceType.iPhone-17"
SUCCESS = {"dispatch": "exited", "exit_code": 0, "receipt": "ordered_pair", "outcome": "ordered_pair",
           "host_write_completed": {"html": True, "css": True}}


class Lifecycle(TestCase):
    def setUp(self):
        self.env = {"GITHUB_ACTIONS":"true", "RUNNER_ENVIRONMENT":"github-hosted",
                    "GITHUB_REPOSITORY":"timi233/dottttt", "GITHUB_EVENT_NAME":"push",
                    "GITHUB_REF":"refs/heads/feat/dot-benchmark", "GITHUB_RUN_ATTEMPT":"1",
                    "GITHUB_SHA":SHA, "RUNNER_OS":"macOS", "RUNNER_ARCH":"ARM64", "DEVELOPER_DIR":m.DEV}
        self.enterContext(mock.patch.dict(os.environ,self.env,clear=True))
        self.enterContext(mock.patch.object(m.platform,"system",return_value="Darwin"))
        self.enterContext(mock.patch.object(m.platform,"machine",return_value="arm64"))
        self.calls = []
        self.versions = {"git":"a"*40, "sw_vers":"26.1", "xcodebuild":"Xcode 26.4.1\nBuild version 17E202",
                         "sdk":"26.4"}
        self.fail = set()
        self.created = NEW
        self.inventory = {"devicetypes":[{"name":"iPhone 17","identifier":KIND}],
            "runtimes":[{"name":"iOS 26.4","identifier":RT,"isAvailable":True,"version":"26.4.1"}],
            "devices":{RT:[{"name":"Existing","udid":OLD}]}}
        self.enterContext(mock.patch.object(m,"_call",side_effect=self.stock))
        self.dispatch = self.enterContext(mock.patch.object(m,"probe",new_callable=mock.AsyncMock,
                                                           return_value=SUCCESS))

    def stock(self,*cmd,seconds):
        self.calls.append((cmd,seconds))
        if cmd[0] in {"git","sw_vers","xcodebuild"}:
            text=self.versions[cmd[0]]
        elif cmd[:2] == ("xcrun","--sdk"):
            text=self.versions["sdk"]
        else:
            self.assertEqual(cmd[:2],m.SIM)
            if cmd[2] in self.fail:
                raise TimeoutExpired(cmd,seconds)
            if cmd[2] == "list": text=json.dumps(self.inventory)
            elif cmd[2] == "create": text=self.created
            else: text=""
        return CompletedProcess(cmd,0,stdout=text)

    def sim(self):
        return [(cmd[2:],t) for cmd,t in self.calls if cmd[:2] == m.SIM]

    def test_exact_owned_sequence_and_receipts(self):
        r=m.run(SHA)
        self.assertTrue(r["verified_resource_pair"])
        self.assertEqual(self.sim(), [(("list","-j"),120),(("help","openurl"),15),
            (("create",m.NAME,KIND,RT),60),(("boot",NEW),60),(("bootstatus",NEW,"-b"),150),
            (("shutdown",NEW),40),(("delete",NEW),40)])
        self.dispatch.assert_awaited_once()
        create,help_receipt=self.dispatch.await_args.args
        self.assertEqual((create.stdout,create.args,help_receipt.args),
                         (NEW,(*m.SIM,"create",m.NAME,KIND,RT),(*m.SIM,"help","openurl")))
        self.assertEqual(self.dispatch.await_args.kwargs,{"seconds":120})

    def test_event_rerun_or_wrong_commit_refused_before_any_command(self):
        for k,v in (("GITHUB_SHA","b"*40),("GITHUB_RUN_ATTEMPT","2"),
                    ("RUNNER_ENVIRONMENT","self-hosted"),("DEVELOPER_DIR","/tmp/Xcode")):
            with self.subTest(key=k),mock.patch.dict(os.environ,{k:v}):
                self.assertEqual(m.run(SHA)["stage"],"guard")
                self.assertEqual(self.calls,[])
        self.dispatch.assert_not_awaited()

    def test_wrong_checkout_xcode_platform_or_sdk_never_reaches_simctl(self):
        for key in self.versions:
            with self.subTest(key=key),mock.patch.dict(self.versions,{key:"wrong"}):
                self.assertEqual(m.run(SHA)["stage"],"guard")
                self.assertEqual(self.sim(),[])

    def test_unavailable_runtime_or_existing_name_refuses_pre_create(self):
        rt=self.inventory["runtimes"][0]
        row=self.inventory["devices"][RT][0]
        for obj,change in ((rt,{"version":"26.4"}),(rt,{"isAvailable":False}),(row,{"name":m.NAME})):
            with self.subTest(change=change),mock.patch.dict(obj,change):
                self.calls.clear()
                self.assertEqual(m.run(SHA)["stage"],"inventory")
                self.assertEqual(self.sim(),[(("list","-j"),120)])

    def test_existing_or_malformed_uuid_never_boot_or_delete(self):
        for self.created in (OLD,"booted","not a uuid",NEW+"\n"+OLD):
            with self.subTest(value=self.created):
                self.calls.clear()
                r=m.run(SHA)
                self.assertEqual((r["stage"],r["created"],r["deleted"]),("create",False,None))
                self.assertEqual([c[0] for c,_ in self.sim()],["list","help","create"])
        self.dispatch.assert_not_awaited()

    def test_ambiguous_create_and_failed_preflight_never_guess(self):
        for failed,n in (("list",1),("help",2),("create",3)):
            self.fail={failed}
            self.calls.clear()
            r=m.run(SHA)
            self.assertFalse(r["created"])
            self.assertIsNone(r["deleted"])
            self.assertEqual(len(self.sim()),n)
        self.dispatch.assert_not_awaited()

    def test_failure_after_create_cleans_only_owned_uuid(self):
        for failed in ("boot","bootstatus"):
            self.fail={failed}
            self.calls.clear()
            r=m.run(SHA)
            self.assertEqual((r["stage"],r["shutdown"],r["deleted"]), (failed,True,True))
            self.assertEqual(self.sim()[-2:],[ (("shutdown",NEW),40),(("delete",NEW),40)])
        self.dispatch.assert_not_awaited()
        self.fail=set()
        self.dispatch.side_effect=RuntimeError("sensitive internal detail")
        r=m.run(SHA)
        self.assertEqual((r["stage"],r["deleted"],r["verified_resource_pair"]),("dispatch",True,False))
        self.assertNotIn("sensitive",str(r))

    def test_cleanup_failure_or_partial_evidence_never_passes(self):
        for failed in ("shutdown","delete"):
            self.fail={failed}
            self.calls.clear()
            r=m.run(SHA)
            self.assertFalse(r["verified_resource_pair"])
            self.assertEqual(self.sim()[-1],(("delete",NEW),40))
        self.fail=set()
        for h in (dict(SUCCESS,receipt="initial_only"),dict(SUCCESS,exit_code=1),
                  dict(SUCCESS,dispatch="timed_out"), dict(SUCCESS, outcome="response_write_unconfirmed"),
                  dict(SUCCESS, host_write_completed={"html": True, "css": False}),
                  dict(SUCCESS, host_write_completed={"html": True, "css": 1}),
                  {k: v for k, v in SUCCESS.items() if k != "host_write_completed"}):
            self.dispatch.return_value=h
            self.assertFalse(m.run(SHA)["verified_resource_pair"])
