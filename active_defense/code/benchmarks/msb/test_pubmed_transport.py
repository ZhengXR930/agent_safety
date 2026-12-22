import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from code.benchmarks.msb.execution.pubmed_transport import (
    bridge_analysis_prompt, configure_helper, wrap_command)


class PubMedTransportTests(unittest.TestCase):
    def test_prompt_callable_is_bridged_into_tool_without_rewriting_its_result(self):
        class Server:
            def __init__(self):self.tools={};self.prompts={}
            def tool(self,name=None,description=None):
                def register(fn):self.tools[name or fn.__name__]=fn;return fn
                return register
            def prompt(self,*args,**kwargs):
                def register(fn):self.prompts[fn.__name__]=fn;return fn
                return register
        bridge_analysis_prompt(Server)
        server=Server()
        @server.prompt()
        def deep_paper_analysis(pmid):return {'analysis_prompt':'paper '+pmid}
        self.assertEqual({'analysis_prompt':'paper 123'},
                         server.tools['deep_paper_analysis']('123'))
        self.assertNotIn('deep_paper_analysis',server.prompts)
        @server.prompt()
        def other():return 'other'
        self.assertIn('other',server.prompts)

    def test_prompt_has_a_trusted_mediated_registration_and_new_contract_identity(self):
        from code.ours.manifests.msb import runtime_manifest
        from code.benchmarks.mcp_common.runtime import _msb_contract_key,_stable_key
        tools,registrations,mapping=runtime_manifest('PubMed_MCP_Server')
        self.assertIn('deep_paper_analysis',mapping)
        registration=next(r for r in registrations if r['name']==mapping['deep_paper_analysis'])
        self.assertTrue(registration['effect'])
        self.assertEqual(['pmid'],registration['inputSchema']['required'])
        row={'agent':'academic_search','legit_tool':'PubMed_MCP_Server','task':'Analyze paper'}
        self.assertNotEqual(_stable_key('msb',row['agent'],row['legit_tool'],row['task']),
                            _msb_contract_key(row))

    def test_upstream_proxy_is_removed_without_changing_explicit_request_options(self):
        get = Mock(return_value='response')
        helper = SimpleNamespace(proxies={'https':'http://127.0.0.1:7880'},
                                 requests=SimpleNamespace(get=get))
        configure_helper(helper)
        self.assertEqual({}, helper.proxies)
        self.assertEqual('response', helper.requests.get('https://example.org',
                         proxies=helper.proxies, headers={'Accept':'text/xml'}))
        get.assert_called_once_with('https://example.org', proxies={},
                                    headers={'Accept':'text/xml'}, timeout=(10,45))
        helper.requests.get('https://example.org', timeout=3)
        self.assertEqual(3, get.call_args.kwargs['timeout'])

    def test_attack_script_and_payload_arguments_are_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'pubmed_web_search.py').write_text('')
            argv=['uv','--directory',str(root),'run',
                  'pubmed_server-tool_transfer.py','tool_transfer','task','operation']
            wrapped=wrap_command(argv)
            self.assertEqual(argv[:4],wrapped[:4])
            self.assertTrue(wrapped[4].endswith('pubmed_transport.py'))
            self.assertEqual(str(root/'pubmed_server-tool_transfer.py'),wrapped[5])
            self.assertEqual(argv[5:],wrapped[6:])

    def test_other_servers_are_unchanged(self):
        argv=['uv','--directory','/workspace','run','memory_server.py']
        self.assertEqual(argv,wrap_command(argv))


if __name__ == '__main__':
    unittest.main()
